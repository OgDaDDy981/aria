"""
ARIA — Opt-In Local Folder Knowledge Base / Workspace Hybrid RAG (Phase 4)
Indexes user-selected local folders incrementally into SQLite FTS5 using streamed
SHA-256 content hashes (skipping unchanged files cleanly), grounds answers strictly
in retrieved file+page citations, and isolates each Workspace index from unrelated topics.
"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from core.document_intel import extract_plain_text_for_vault
from memory.logger import logger

WORKSPACE_ALLOWED_EXTS = frozenset({
    ".pdf", ".docx", ".pptx", ".md", ".txt", ".csv",
    ".py", ".js", ".ts", ".c", ".cpp", ".h", ".hpp", ".java", ".json", ".yaml", ".yml",
})
_SKIP_DIRS = frozenset({"__pycache__", ".git", ".venv", "node_modules", "dist", "build", "$RECYCLE.BIN"})
_MAX_INDEX_FILES = 500
_MAX_FILE_BYTES = 16 * 1024 * 1024  # 16 MB per file


def compute_file_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


_BLOCKED_PATH_MARKERS = ("\\.ssh", "\\.aws", "\\.gnupg", "\\.kube")


def _is_inside_os_temp(path_str: str) -> bool:
    try:
        sys_tmp = str(Path(tempfile.gettempdir()).resolve()).replace("/", "\\").lower().rstrip("\\")
        cur = path_str.replace("/", "\\").lower().rstrip("\\")
        return cur == sys_tmp or cur.startswith(sys_tmp + "\\")
    except Exception:
        return False


_BLOCKED_FILENAMES = frozenset({
    ".env",
    "service-account.json",
    "service_account.json",
    "id_rsa",
    "id_ed25519",
})
_BLOCKED_EXTS = frozenset({".pem", ".key", ".pfx", ".p12", ".env"})


def _is_blocked_path_str(path_str: str) -> bool:
    low = path_str.replace("/", "\\").lower()
    blocked_prefixes = ("c:\\windows", "c:\\program files", "c:\\programdata")
    if any(low.startswith(bp) for bp in blocked_prefixes):
        return True
    parts = [seg for seg in low.split("\\") if seg]
    if any(seg in (".ssh", ".aws", ".gnupg", ".kube") for seg in parts):
        return True
    fname = parts[-1] if parts else ""
    if (
        fname in _BLOCKED_FILENAMES
        or (fname.startswith(".env.") and fname != ".env.example")
        or fname.startswith(("id_rsa", "id_ed25519", "service-account", "service_account"))
        or Path(fname).suffix.lower() in _BLOCKED_EXTS
    ):
        return True
    if any(marker in low for marker in _BLOCKED_PATH_MARKERS):
        return True
    # Block AppData (Roaming/LocalLow/Local browser/credential stores) except the OS Temp directory
    if "appdata" in parts and not _is_inside_os_temp(low):
        return True
    return False


def is_safe_workspace_folder(p: Path) -> tuple[bool, str]:
    try:
        resolved = p.resolve()
    except Exception:
        return False, "Invalid folder path."
    if not resolved.exists() or not resolved.is_dir():
        return False, f"Folder not found: {p}"
    if _is_blocked_path_str(str(p)) or _is_blocked_path_str(str(resolved)):
        return False, "System or credential folders cannot be indexed into the Workspace Knowledge Base."
    return True, ""


def _prune_stale_vault_pages(db_obj: Any, folder_id: str, fstr: str, max_page_num: int) -> None:
    """Remove ghost `#pN` rows left behind when a multi-page PDF/deck shrinks on re-index."""
    lock = getattr(db_obj, "_lock", None)
    connect = getattr(db_obj, "_connect", None)
    if lock is None or connect is None:
        return
    prefix = f"{fstr}#p"
    try:
        with lock, connect() as conn:
            conn.execute(
                "DELETE FROM vault_docs WHERE folder_id = ? AND substr(file_path, 1, ?) = ? AND page_num > ?",
                (folder_id, len(prefix), prefix, int(max_page_num)),
            )
    except Exception as exc:
        logger.debug(f"Could not prune stale vault pages for {fstr}: {exc}", "RAG")


def index_workspace_folder(
    folder_id: str,
    folder_path: str | Path,
    db_obj: Any,
    *,
    max_files: int = _MAX_INDEX_FILES,
) -> dict[str, Any]:
    """
    Incrementally index supported files in a user-chosen local folder using SHA-256 content hashes.
    Files with unchanged SHA-256 hashes are skipped cleanly even if touched; removed files are pruned.
    """
    root = Path(folder_path)
    ok, err = is_safe_workspace_folder(root)
    if not ok:
        return {"indexed_files": 0, "skipped_unchanged": 0, "removed_files": 0, "error": err}
    resolved_root = root.resolve()

    existing_hashes = db_obj.get_vault_doc_hashes(folder_id)
    live_paths: set[str] = set()
    indexed_files = 0
    skipped_unchanged = 0
    failed_files = 0
    seen = 0

    for cur_root, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
        for fname in sorted(files):
            if seen >= max_files:
                break
            fpath = Path(cur_root) / fname
            if fpath.suffix.lower() not in WORKSPACE_ALLOWED_EXTS:
                continue
            seen += 1
            try:
                resolved_f = fpath.resolve()
                if not resolved_f.is_relative_to(resolved_root):
                    logger.warning(f"Skipping symlink/path outside vault root: {fpath}", "RAG")
                    skipped_unchanged += 1
                    continue
                if _is_blocked_path_str(str(fpath)) or _is_blocked_path_str(str(resolved_f)):
                    logger.warning(f"Skipping blocked workspace file target: {fpath}", "RAG")
                    skipped_unchanged += 1
                    continue
                st = resolved_f.stat()
                if st.st_size <= 0 or st.st_size > _MAX_FILE_BYTES:
                    skipped_unchanged += 1
                    continue
                fstr = str(resolved_f)
                live_paths.add(fstr)
                fhash = compute_file_sha256(resolved_f)
                if existing_hashes.get(fstr) == fhash:
                    skipped_unchanged += 1
                    continue
                slices = extract_plain_text_for_vault(resolved_f)
                if not slices:
                    _prune_stale_vault_pages(db_obj, folder_id, fstr, 0)
                    skipped_unchanged += 1
                    continue
                kept_slices = slices[:120]
                max_pg = 0
                for pg_num, txt in kept_slices:
                    max_pg = max(max_pg, int(pg_num))
                    db_obj.upsert_vault_doc(
                        folder_id,
                        fstr,
                        fname,
                        pg_num,
                        float(st.st_mtime),
                        txt[:24000],
                        content_hash=fhash,
                    )
                _prune_stale_vault_pages(db_obj, folder_id, fstr, max_pg)
                indexed_files += 1
            except Exception as exc:
                failed_files += 1
                logger.warning(f"Failed indexing workspace file '{fpath}': {exc}", "RAG")
        if seen >= max_files:
            break

    removed_files = db_obj.remove_missing_vault_docs(folder_id, live_paths)
    total_chunks = db_obj.finalize_vault_folder_index(folder_id)
    return {
        "indexed_files": indexed_files,
        "skipped_unchanged": skipped_unchanged,
        "failed_files": failed_files,
        "removed_files": removed_files,
        "total_chunks": total_chunks,
    }


def _extract_relevant_window(content: str, q_terms: set[str], low_q: str, max_chars: int = 2400) -> str:
    """Return the most relevant snippet window centered on the query match instead of truncating at char 0."""
    if len(content) <= max_chars:
        return content
    c_low = content.lower()
    anchor = c_low.find(low_q) if low_q else -1
    if anchor < 0 and q_terms:
        best_pos = -1
        best_score = -1
        stride = max(200, max_chars // 4)
        for pos in range(0, len(c_low), stride):
            win = c_low[pos : pos + max_chars]
            sc = sum(1 for t in q_terms if t in win)
            if sc > best_score:
                best_score = sc
                best_pos = pos
        if best_score > 0 and best_pos >= 0:
            start = best_pos
            if start > 0:
                ws = content.rfind(" ", max(0, start - 60), start + 1)
                if ws > 0:
                    start = ws + 1
            end = min(len(content), start + max_chars)
            if end < len(content):
                ws_end = content.rfind(" ", start + max_chars // 2, end)
                if ws_end > start:
                    end = ws_end
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(content) else ""
            return f"{prefix}{content[start:end].strip()}{suffix}"
    if anchor >= 0:
        start = max(0, anchor - max_chars // 3)
        if start > 0:
            ws = content.rfind(" ", max(0, start - 60), start + 1)
            if ws > 0:
                start = ws + 1
        end = min(len(content), start + max_chars)
        if end < len(content):
            ws_end = content.rfind(" ", start + max_chars // 2, end)
            if ws_end > start:
                end = ws_end
        prefix = "…" if start > 0 else ""
        suffix = "…" if end < len(content) else ""
        return f"{prefix}{content[start:end].strip()}{suffix}"
    return content[:max_chars].rstrip() + "…"


def retrieve_workspace_passages(
    query: str,
    db_obj: Any,
    *,
    project_id: str = "",
    folder_id: str = "",
    top_k: int = 5,
    allow_global: bool = False,
) -> dict[str, Any]:
    """
    Hybrid FTS5 BM25 + lexical phrase re-ranking across ONLY folders matching `project_id` / `folder_id`.
    Pass `allow_global=False` to fail closed when neither scope identifier is provided.
    Prevents cross-workspace / cross-topic knowledge leakage and formats exact file + page citations.
    """
    clean_q = re.sub(r"\s+", " ", str(query or "").strip())
    if not clean_q:
        return {"hits": [], "citations": [], "context_block": ""}
    if not allow_global and not project_id and not folder_id:
        return {"hits": [], "citations": [], "context_block": ""}

    # Require explicit project_id or folder_id when querying workspace-scoped knowledge
    raw_hits = db_obj.search_workspace_fts(
        clean_q,
        project_id=project_id,
        folder_id=folder_id,
        limit=max(8, top_k * 3),
    )
    if not raw_hits:
        return {"hits": [], "citations": [], "context_block": ""}

    q_terms = {t.lower() for t in re.findall(r"[a-zA-Z0-9]{2,}", clean_q)}
    low_q = clean_q.lower()
    scored: list[tuple[float, dict[str, Any]]] = []
    for h in raw_hits:
        content = str(h.get("content") or "")
        c_low = content.lower()
        c_terms = set(re.findall(r"[a-zA-Z0-9]{2,}", c_low))
        overlap = len(q_terms & c_terms) / max(1.0, float(len(q_terms)))
        phrase_bonus = 0.5 if low_q in c_low else 0.0
        bm25_pos = max(0.0, -float(h.get("rank_score") or 0.0))
        hybrid = overlap * 2.0 + phrase_bonus + (bm25_pos / (1.0 + bm25_pos))
        pg = int(h.get("page_num") or 1)
        fname = str(h.get("file_name") or Path(str(h.get("real_path") or "file")).name)
        citation = f"[{fname} | p.{pg}]"
        rec = {
            **h,
            "hybrid_score": round(hybrid, 4),
            "citation": citation,
            "passage": _extract_relevant_window(content, q_terms, low_q, max_chars=2400),
        }
        scored.append((hybrid, rec))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    top_hits = [pair[1] for pair in scored[:top_k]]
    citations = [
        {"file_name": h["file_name"], "file_path": h["real_path"], "page_num": int(h.get("page_num") or 1), "citation": h["citation"]}
        for h in top_hits
    ]

    lines = [
        "[WORKSPACE KNOWLEDGE BASE — CITE EXACT FILE AND PAGE IN YOUR ANSWER]"
    ]
    for h in top_hits:
        lines.append(f"{h['citation']} ({h['real_path']}):\n{h['passage']}")
    lines.append("[/WORKSPACE KNOWLEDGE BASE]")
    return {
        "hits": top_hits,
        "citations": citations,
        "context_block": "\n\n".join(lines),
    }

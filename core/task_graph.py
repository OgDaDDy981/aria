"""
ARIA — Structured Multi-Goal Task Graph, Checkpoints & Grammar Schemas
Decomposes compound requests into ordered 1-3 step sub-goals with dependency-bound
checkpoints, per-step tool budgets (<= 8), and JSON Schemas for Ollama structured outputs.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

# ─── Native Ollama Structured Output JSON Schemas (Item 7) ─────────────────────

TASK_GRAPH_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["subgoals"],
    "properties": {
        "subgoals": {
            "type": "array",
            "minItems": 1,
            "maxItems": 6,
            "items": {
                "type": "object",
                "required": ["id", "title", "objective", "domain"],
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "objective": {"type": "string"},
                    "domain": {
                        "type": "string",
                        "enum": [
                            "document_extract",
                            "math_solve",
                            "visualize",
                            "document_create",
                            "code_exec",
                            "file_manage",
                            "browser_web",
                            "desktop_os",
                            "general",
                        ],
                    },
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                },
            },
        }
    },
}

VISUAL_SPEC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["type", "title", "data"],
    "properties": {
        "version": {"type": "integer"},
        "type": {"type": "string"},
        "title": {"type": "string"},
        "data": {"type": "object"},
    },
}

SLIDE_BLUEPRINT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["clean_title", "slides"],
    "properties": {
        "clean_title": {"type": "string"},
        "short_header": {"type": "string"},
        "slides": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["title", "points"],
                "properties": {
                    "slide_id": {"type": "string"},
                    "title": {"type": "string"},
                    "points": {"type": "array", "items": {"type": "string"}},
                    "speaker_notes": {"type": "string"},
                    "visual_kind": {"type": "string", "enum": ["web_photo", "vector_diagram", "none"]},
                    "visual_query": {"type": "string"},
                },
            },
        },
    },
}

_DOMAIN_TOOL_SLICES: dict[str, list[str]] = {
    "document_extract": ["file_manager", "system_info"],
    "math_solve": ["code_runner", "visualizer"],
    "visualize": ["visualizer", "code_runner"],
    "document_create": ["content_generator", "office_suite", "file_manager", "visualizer"],
    "code_exec": ["code_runner", "file_manager", "system_info"],
    "file_manage": ["file_manager", "code_runner", "system_info"],
    "browser_web": ["browser_control", "desktop_automation"],
    "desktop_os": ["desktop_automation", "file_manager", "code_runner", "system_info"],
    "general": ["file_manager", "browser_control", "desktop_automation", "content_generator", "office_suite", "code_runner", "visualizer", "system_info"],
}


@dataclass
class SubGoal:
    id: str
    index: int
    title: str
    objective: str
    domain: str = "general"
    tools: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    status: str = "pending"  # pending | running | completed | failed | skipped
    checkpoint: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _infer_clause_domain(clause: str, has_attachments: bool = False) -> str:
    low = clause.lower()
    if re.search(r"\b(?:search|browse|website|url|http|chrome|edge|youtube|whatsapp|gmail|click|dropdown|modal|drawer|tab|popover|alerts?|war\s+room|wizard|briefing|button|checkbox|mark\s+all\s+read)\b", low):
        if not re.search(r"\b(?:word|docx|pptx?|powerpoint|excel|xlsx|pdf|desktop\s+app|notepad)\b", low):
            return "browser_web"
    if re.search(r"\b(?:read(?!\s*:|\s+all\b)|extract|parse|from\s+(?:the\s+)?(?:attached|pdf|file|document))\b", low) and not re.search(r"\b(?:create|save|put\s+in(?:to)?|word|pptx|pdf|template|mark\s+all)\b", low):
        return "document_extract"
    if re.search(r"\b(?:plot|graph|chart|diagram|visuali[sz]e|draw|histogram)\b", low):
        return "visualize"
    if re.search(r"\b(?:create|make|build|put|export|save|generate|insert|write)\b.*\b(?:word|docx|pptx?|powerpoint|pdf|excel|xlsx|template|slides?|report|notes|desktop)\b", low) or re.search(r"\b(?:save\s+(?:it\s+)?(?:to|on|in)\s+(?:desktop|documents|downloads))\b", low):
        return "document_create"
    if re.search(r"\b(?:solve|compute|calculate|derive|integral|derivative|matrix|eigenvalue|equation)\b", low):
        return "math_solve"
    if re.search(r"\b(?:python|c\+\+|c\s+program|powershell|script|csv|batch\s+rename|process\s+files|compile|run)\b", low):
        return "code_exec"
    if re.search(r"\b(?:organize|move|copy|rename|delete|list\s+files|folder|directory|zip|archive)\b", low):
        return "file_manage"
    if re.search(
        r"\b(?:open|close|launch|window|focus|screenshot|settings?|ms-settings|control\s+panel|device\s+manager|"
        r"bluetooth|headphone|heaphone|earbud|headset|airpods?|pair(?:ing)?|unpair|"
        r"wi[\-\s]?fi|hotspot|volume|brightness|mute|unmute|dark\s+mode|light\s+mode|windows\s+theme|wallpaper|"
        r"night\s+light|airplane\s+mode|recycle\s+bin|connect\s+(?:it|to)|disconnect(?:\s+from)?)\b",
        low,
    ):
        return "desktop_os"
    return "document_extract" if has_attachments else "general"


_REPORTING_TAIL_RE = re.compile(
    r"^(?:tell|say|let\s+(?:me|us)\s+know|report|inform|notify|reply|respond|answer|show\s+(?:me\s+)?(?:the\s+)?(?:result|status|outcome))\b",
    re.IGNORECASE,
)


def decompose_compound_command(
    command: str,
    *,
    has_attachments: bool = False,
    inference: Any = None,
) -> list[SubGoal]:
    """
    Split genuine multi-stage compound prompts into ordered 1-3 step SubGoals
    preserving upstream artifact/checkpoint bindings; single self-contained requests
    remain a single node (zero extra planning overhead).
    """
    raw = re.sub(r"\s+", " ", str(command or "").strip())
    if not raw:
        return []

    # Do NOT fragment single-document creation specs containing clauses like "for 3 speakers and save to Desktop"
    # (never misclassify file search/open/delete prompts mentioning ".pdf"/"pdf" as document_create).
    single_doc_with_save = bool(
        re.search(r"\b(?:create|make|build|generate|prepare|draft|write|export|render|compile|typeset)\b", raw, re.I)
        and re.search(r"\b(?:powerpoint|presentation|pptx|word\s+doc|docx|pdf)\b", raw, re.I)
        and not re.search(r"\b(?:read\s+(?:the\s+)?pdf|solve\s+|plot\s+|then\s+run|after\s+that|Step\s*2)\b", raw, re.I)
    )
    if single_doc_with_save:
        dom = "document_create"
        return [SubGoal(id="sg_1", index=1, title=raw[:64], objective=raw, domain=dom, tools=list(_DOMAIN_TOOL_SLICES[dom][:8]))]

    # Split sequentially on strong workflow separators (", then ", "; ", " then ", " after that ", and action-verb comma chains)
    # while NEVER splitting conditional branches ("if not seen then tell not present", "if present then connect it").
    parts: list[str] = []
    if re.search(r"(?:;\s*|\b(?:and\s+then|then|after\s+that)\b|,\s*(?=(?:read|extract|solve|answer|compute|plot|graph|chart|put|insert|export|save|convert|run|organize|send|open)\b))", raw, re.I):
        raw_chunks = re.split(
            r"\s*(?:;\s*|\b(?:and\s+then|then|after\s+that)\b|,\s*(?=(?:read|extract|solve|answer|compute|plot|graph|chart|put|insert|export|save|convert|run|organize|send|open)\b))\s*",
            raw,
            flags=re.I,
        )
        cleaned_chunks = [c.strip(" ,.") for c in raw_chunks if len(c.strip(" ,.")) >= 4]
        # Re-join conditional "if ... then <consequence>" and pure reporting tails ("tell not present")
        # back into their preceding operational clause so live OS/browser context stays unified.
        rejoined: list[str] = []
        for ch in cleaned_chunks:
            if rejoined and (
                re.search(r"\bif\b[^.;!]{0,80}$", rejoined[-1], re.I)
                or (
                    _REPORTING_TAIL_RE.match(ch)
                    and not re.search(r"\b(?:word|docx|pptx?|powerpoint|excel|xlsx|pdf|file|folder|email|whatsapp)\b", ch, re.I)
                )
            ):
                rejoined[-1] = f"{rejoined[-1]} then {ch}"
            else:
                rejoined.append(ch)
        parts = rejoined

    # Keep single-origin web UI workflows and single-session desktop/device commands unified
    # without burning 13-24s on LLM task-graph JSON decomposition.
    single_web_session = bool(
        not has_attachments
        and re.search(r"https?://|\b(?:127\.0\.0\.1|localhost)\b", raw, re.I)
        and not re.search(r"\b(?:word|docx|pptx?|powerpoint|excel|xlsx|pdf|python|c\+\+|powershell|script|organize|rename\s+files|zip|archive|save\s+to\s+(?:desktop|documents|downloads))\b", raw, re.I)
    )
    if single_web_session:
        dom = "browser_web"
        return [SubGoal(id="sg_1", index=1, title=raw[:64], objective=raw, domain=dom, tools=list(_DOMAIN_TOOL_SLICES[dom][:8]))]

    single_desktop_session = bool(
        not has_attachments
        and _infer_clause_domain(raw, has_attachments=False) == "desktop_os"
        and not re.search(r"\b(?:word|docx|pptx?|powerpoint|excel|xlsx|pdf|python|c\+\+|powershell|script|organize|rename\s+files|zip|archive|save\s+to\s+(?:desktop|documents|downloads)|plot|graph|chart|diagram)\b", raw, re.I)
    )
    if single_desktop_session:
        dom = "desktop_os"
        return [SubGoal(id="sg_1", index=1, title=raw[:64], objective=raw, domain=dom, tools=list(_DOMAIN_TOOL_SLICES[dom][:8]))]

    # Optional structured-output JSON-Schema planning on dense multi-stage commands when inference is available
    if len(parts) < 2 and inference is not None and hasattr(inference, "generate_json") and len(raw.split()) >= 18 and raw.count(" and ") >= 2:
        try:
            g_res = inference.generate_json(
                prompt=f"Break this multi-step request into 2 to 5 concrete sub-goals:\n{raw}",
                system_prompt="Decompose compound user tasks cleanly without losing recipients, filenames, templates, or plot equations.",
                max_tokens=450,
                json_schema=TASK_GRAPH_JSON_SCHEMA,
            )
            if getattr(g_res, "success", False) and (g_res.text or "").strip():
                from models.base_client import parse_llm_json_response
                jr = parse_llm_json_response(g_res)
                parsed = jr.parsed if jr.success and isinstance(jr.parsed, dict) else None
                sgs = parsed.get("subgoals") if isinstance(parsed, dict) else None
                if isinstance(sgs, list) and len(sgs) >= 2:
                    out: list[SubGoal] = []
                    prev_id = ""
                    seen_ids: set[str] = set()
                    for idx, item in enumerate(sgs[:6], 1):
                        if not isinstance(item, dict):
                            continue
                        raw_sid = str(item.get("id") or f"sg_{idx}").strip()
                        sid = raw_sid if re.fullmatch(r"[A-Za-z0-9_-]{1,24}", raw_sid) else f"sg_{idx}"
                        if sid in seen_ids:
                            sid = f"sg_{idx}"
                        seen_ids.add(sid)
                        dom = str(item.get("domain") or "general")
                        if dom not in _DOMAIN_TOOL_SLICES:
                            dom = "general"
                        raw_deps = item.get("depends_on")
                        deps = [str(d).strip() for d in raw_deps if str(d).strip()] if isinstance(raw_deps, list) else ([prev_id] if prev_id else [])
                        out.append(SubGoal(
                            id=sid,
                            index=len(out) + 1,
                            title=str(item.get("title") or f"Step {idx}")[:72],
                            objective=str(item.get("objective") or raw)[:400],
                            domain=dom,
                            tools=list(_DOMAIN_TOOL_SLICES[dom][:8]),
                            depends_on=deps,
                        ))
                        prev_id = sid
                    if len(out) >= 2:
                        valid_ids = {sg.id for sg in out}
                        # Validate depends_on existence and strip dangling/self refs
                        for sg in out:
                            sg.depends_on = [d for d in dict.fromkeys(sg.depends_on) if d in valid_ids and d != sg.id]
                        # Cycle detection via Kahn's algorithm; fall back to linear chain if cyclic
                        indeg = {sg.id: len(sg.depends_on) for sg in out}
                        adj: dict[str, list[str]] = {sg.id: [] for sg in out}
                        for sg in out:
                            for d in sg.depends_on:
                                adj[d].append(sg.id)
                        q_kahn = [sid_k for sid_k, deg in indeg.items() if deg == 0]
                        visited = 0
                        while q_kahn:
                            cur = q_kahn.pop(0)
                            visited += 1
                            for nxt in adj.get(cur, ()):
                                indeg[nxt] -= 1
                                if indeg[nxt] == 0:
                                    q_kahn.append(nxt)
                        if visited != len(out):
                            for idx_sg, sg in enumerate(out):
                                sg.depends_on = [out[idx_sg - 1].id] if idx_sg > 0 else []
                        return out
        except Exception:
            pass

    if len(parts) <= 1:
        dom = _infer_clause_domain(raw, has_attachments=has_attachments)
        return [SubGoal(id="sg_1", index=1, title=raw[:64], objective=raw, domain=dom, tools=list(_DOMAIN_TOOL_SLICES[dom][:8]))]

    # Coalesce pure trailing save directive ("save to Desktop") into its immediately preceding creation/file subgoal
    merged: list[str] = []
    for cl in parts:
        if merged and re.match(r"^(?:save|put|store|export)(?:\s+it)?\s+(?:to|in|into|on)\s+(?:the\s+|my\s+)?(?:desktop|documents|downloads)\b", cl, re.I):
            merged[-1] = f"{merged[-1]}, and {cl}"
        else:
            merged.append(cl)

    subgoals: list[SubGoal] = []
    for idx, cl in enumerate(merged[:6], 1):
        dom = _infer_clause_domain(cl, has_attachments=has_attachments)
        prev_id = f"sg_{idx - 1}"
        subgoals.append(SubGoal(
            id=f"sg_{idx}",
            index=idx,
            title=cl[0].upper() + cl[1:64] if len(cl) > 1 else cl,
            objective=cl,
            domain=dom,
            tools=list(_DOMAIN_TOOL_SLICES.get(dom, _DOMAIN_TOOL_SLICES["general"])[:8]),
            depends_on=[prev_id] if idx > 1 else [],
        ))

    # Keep continuous single-session UI perception chains (browser_web / desktop_os only) unified
    # so the Perceive -> Reason -> Act -> Re-Observe loop preserves full context without resetting per click.
    if len(subgoals) >= 2 and not has_attachments and all(sg.domain in ("browser_web", "desktop_os") for sg in subgoals):
        dom = "browser_web" if any(sg.domain == "browser_web" for sg in subgoals) else "desktop_os"
        tools = list(dict.fromkeys([t for sg in subgoals for t in sg.tools]))[:8]
        return [SubGoal(id="sg_1", index=1, title=raw[:64], objective=raw, domain=dom, tools=tools)]

    # Do not invoke LLM task-graph JSON decomposition on a single-session conditional OS/device command
    return subgoals


def format_upstream_checkpoint_context(subgoals: list[SubGoal], up_to_index: int) -> str:
    """Serialize completed upstream checkpoints cleanly so downstream subgoals inherit real artifacts/results."""
    lines: list[str] = []
    for sg in subgoals:
        if sg.index >= up_to_index or sg.status != "completed":
            continue
        cp = sg.checkpoint or {}
        arts = [str(a.get("file_path") or a.get("name") or "") for a in (cp.get("artifacts") or []) if isinstance(a, dict)]
        out_s = str(cp.get("output_excerpt") or cp.get("summary") or "").strip()
        bit = f"[Checkpoint Step {sg.index} ({sg.title})]: status=completed"
        if arts:
            bit += f" | artifacts={', '.join(a for a in arts if a)}"
        if out_s:
            bit += f" | output={out_s[:420]}"
        lines.append(bit)
    return "\n".join(lines)

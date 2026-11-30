"""
ARIA — Intent Recognition, Typo Normalization, Ambiguity Detection & Fast-Path Router (v5.1)
Handles trivial deterministic tasks directly without invoking expensive LLM inference,
detects single-shot document workflows, and identifies material domain ambiguity
against conversation/attachment/memory context before generating off-target content.
"""

from __future__ import annotations

import ast
import csv
import datetime
import json
import operator
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from core.contracts import (
    DeliverableSpec,
    DeliverableType,
    IntentCategory,
    NamedEntity,
    OutcomeRequirement,
    PlanStepContract,
    ResponseMode,
    TaskContract,
    VISUAL_DELIVERABLE_TYPES,
)

# Safe AST math operators (no eval)
_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def safe_eval_math(expr: str) -> float | int | None:
    """Evaluate a pure arithmetic expression safely using Python AST."""
    cleaned = expr.strip().replace("^", "**").replace("×", "*").replace("÷", "/")
    if not cleaned or len(cleaned) > 120:
        return None
    if not re.fullmatch(r"[0-9\s\+\-\*/%\(\)\.\*]+", cleaned):
        return None
    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> float | int:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            if isinstance(node.op, ast.Pow):
                right = _eval(node.right)
                if abs(right) > 1000:
                    raise ValueError("Exponent too large")
            return _BIN_OPS[type(node.op)](_eval(node.left), _eval(node.right))
        raise ValueError("Unsupported expression")

    try:
        res = _eval(tree)
        if isinstance(res, float) and res.is_integer():
            return int(res)
        return round(res, 6) if isinstance(res, float) else res
    except Exception:
        return None


def normalize_informal_command(command: str) -> str:
    """Normalize common conversational typos and informal abbreviations without mutating code/paths."""
    s = (command or "").strip()
    if not s:
        return s
    replacements = [
        (r"\bopne\b|\boepn\b|\bopn\b", "open"),
        (r"\blauch\b|\blaunc\b", "launch"),
        (r"\bcalcluate\b|\bcalclate\b|\bcalcualte\b", "calculate"),
        (r"\bwaht\b|\bwht\b", "what"),
        (r"\bpls\b|\bplz\b", "please"),
        (r"\bms\s+word\b", "microsoft word"),
        (r"\bms\s+excel\b", "microsoft excel"),
        (r"\bms\s+powerpoint\b", "microsoft powerpoint"),
        (r"\bppt\b", "powerpoint"),
        (r"\bdocx\b", "word document"),
    ]
    out = s
    for pat, repl in replacements:
        # Avoid modifying explicit file extensions like .docx or .ppt
        out = re.sub(rf"(?<!\.){pat}", repl, out, flags=re.IGNORECASE)
    return out


@dataclass
class IntentDecision:
    kind: str  # "deterministic_math" | "deterministic_time" | "deterministic_app" | "deterministic_sysinfo" | "chat" | "agentic"
    payload: dict[str, Any]


@dataclass
class DocumentRequestSpec:
    doc_type: str  # "docx" | "pdf" | "pptx" | "xlsx"
    topic: str
    style: str
    length: str
    open_app: bool
    edit_active_word: bool
    slide_count: Optional[int] = None
    filename_hint: str = ""


_ACTION_VERBS_RE = re.compile(
    r"\b("
    r"open|launch|start|close|kill|focus|arrange|minimize|maximize|"
    r"create|make|generate|prepare|draft|build|compile|execute|run|test|debug|"
    r"save|write|append|insert|add|edit|export|format|"
    r"organize|sort|clean\s+up|move|copy|rename|delete|remove|extract|archive|zip|unzip|duplicate|"
    r"search\s+(?:the\s+)?(?:web|online|internet|downloads|documents|files|for)|research|compare|browse|navigate|download|fill|click|type|"
    r"send|message|whatsapp|"
    r"word|docx|excel|xlsx|spreadsheet|powerpoint|pptx|slides|presentation|pdf|"
    r"c\s+program|c\+\+\s+program|python\s+script|folder|directory|file|screenshot|screen"
    r")\b",
    re.IGNORECASE,
)

_CHAT_PREFIX_RE = re.compile(
    r"^(?:hi|hello|hey|good\s+(?:morning|afternoon|evening)|thanks|thank\s+you|"
    r"who\s+are\s+you|what\s+can\s+you|what\s+is\b|who\s+is\b|why\s+is\b|"
    r"how\s+does\b|explain\b|define\b|summarize\s+the\s+concept|tell\s+me\s+about\b)",
    re.IGNORECASE,
)

_SIMPLE_APP_OPEN_RE = re.compile(
    r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?([a-zA-Z0-9 ._\-]+?)(?:\s+app|\s+application|\s+idle|\s+shell|\s+repl)?[.!?]*$",
    re.IGNORECASE,
)

_KNOWN_SIMPLE_APPS = {
    "calculator", "calc", "notepad", "paint", "mspaint",
    "file explorer", "explorer", "task manager", "terminal", "windows terminal",
    "chrome", "google chrome", "edge", "microsoft edge", "firefox",
    "word", "microsoft word", "excel", "microsoft excel",
    "powerpoint", "microsoft powerpoint", "vs code", "vscode", "code", "python",
}

# Pre-execution check distinguishing conversational coding/explanation from OS actions
_EXPLICIT_CODE_EXEC_RE = re.compile(
    r"\b(?:compile|gcc|g\+\+|execute|run\s+(?:the\s+|a\s+)?(?:python|c|c\+\+|code|script|program|test)|test\s+cases?|"
    r"create\s+(?:a\s+)?(?:c|c\+\+|python)\s+(?:file|script|program)\s+and\s+(?:run|compile|test))\b",
    re.IGNORECASE,
)
_EXPLICIT_WEB_MEDIA_RE = re.compile(
    r"\b(?:youtube|youtu\.be|spotify|vimeo|twitch|netflix|play\s+(?:a\s+)?(?:video|song|music|track|podcast|audio)|"
    r"pause\s+(?:the\s+)?(?:video|music|playback)|resume\s+(?:the\s+)?(?:video|playback)|chrome|msedge|browser)\b",
    re.IGNORECASE,
)

_TIME_RE = re.compile(
    r"^(?:what(?:'s|\s+is)\s+the\s+(?:current\s+)?(?:time(?:\s+and\s+date)?|date(?:\s+and\s+time)?)(?:\s+(?:right\s+now|now))?|"
    r"what\s+time\s+is\s+it(?:\s+(?:right\s+now|now))?|current\s+(?:time(?:\s+and\s+date)?|date(?:\s+and\s+time)?)|"
    r"(?:today'?s?\s+date|date\s+today)|"
    r"tell\s+me\s+the\s+(?:time(?:\s+and\s+date)?|date)(?:\s+(?:right\s+now|now))?|time\s+please)[?!.]*$",
    re.IGNORECASE,
)

_SYSINFO_RE = re.compile(
    r"^(?:check\s+)?(?:system\s+(?:status|info|health|diagnostics|specs)|hardware\s+(?:info|stats|specs)|"
    r"(?:check\s+)?(?:vram|ram|cpu|disk)\s+(?:usage|info|status))[?!.]*$",
    re.IGNORECASE,
)


def classify_intent(command: str, has_attachments: bool = False) -> IntentDecision:
    """Classify user input deterministically before deciding whether AI planning is needed."""
    raw = (command or "").strip()
    cmd = normalize_informal_command(raw)

    # 1. Deterministic Time / Date (zero AI)
    if _TIME_RE.match(cmd):
        now = datetime.datetime.now()
        return IntentDecision(
            kind="deterministic_time",
            payload={"answer": now.strftime("It is %I:%M %p on %A, %B %d, %Y.")},
        )

    # 2. Deterministic Arithmetic (zero AI)
    math_candidate = re.sub(
        r"^(?:please\s+)?(?:calculate|compute|eval(?:uate)?|calc|what\s+is)\s+",
        "",
        cmd,
        flags=re.IGNORECASE,
    ).rstrip("?=. ")
    val = safe_eval_math(math_candidate)
    if val is not None and any(op in math_candidate for op in ("+", "-", "*", "/", "%", "^")):
        return IntentDecision(
            kind="deterministic_math",
            payload={"expression": math_candidate, "answer": f"`{math_candidate}` = **{val}**"},
        )

    # 3. Deterministic System Diagnostics (zero AI)
    if _SYSINFO_RE.match(cmd) and not has_attachments:
        return IntentDecision(kind="deterministic_sysinfo", payload={"info_type": "all"})

    # 4. Deterministic Simple App Launch (zero AI)
    if not has_attachments and not any(w in cmd.lower() for w in ("document", "notes", "blank", "file", "sheet", "deck", "presentation", "report", "inside")):
        m_app = _SIMPLE_APP_OPEN_RE.match(cmd)
        if m_app:
            app_candidate = m_app.group(1).strip().lower()
            if app_candidate in _KNOWN_SIMPLE_APPS:
                canonical = app_candidate.replace("microsoft ", "").replace("google ", "")
                return IntentDecision(kind="deterministic_app", payload={"app_name": canonical})

    # 5. Pure Conversational Q&A / Explanation / Code Generation vs Agentic Execution
    pure_qa_signals = bool(
        re.match(r"^(?:explain|teach\s+me|compare|how\s+does|how\s+do|why\s+does|why\s+is|what\s+is|who\s+is|define|prove|derive|solve|show\s+me\s+how\s+to)\b", cmd, re.IGNORECASE)
        or (re.match(r"^(?:write|give\s+me|show\s+me)\s+(?:a\s+|an\s+)?(?:python|c|c\+\+|java|javascript|sql)?\s*(?:program|function|script|code|example|algorithm)\b", cmd, re.IGNORECASE)
            and not _EXPLICIT_CODE_EXEC_RE.search(cmd)
            and not any(w in cmd.lower() for w in ("save", "document", "file", ".py", ".c", ".cpp", "word", "pdf")))
    )
    if pure_qa_signals and not has_attachments and not _EXPLICIT_WEB_MEDIA_RE.search(cmd):
        if not any(w in cmd.lower() for w in ("word", "excel", "powerpoint", ".docx", ".xlsx", ".pptx", ".pdf", "folder", "downloads", "organize", "compile")):
            return IntentDecision(kind="chat", payload={})

    if not has_attachments and not _ACTION_VERBS_RE.search(cmd):
        if _CHAT_PREFIX_RE.search(cmd) or len(cmd.split()) <= 10:
            return IntentDecision(kind="chat", payload={})

    return IntentDecision(kind="agentic", payload={})


# ── Ambiguity Detection & Single-Shot Document Intent Extraction ──────────────

_AMBIGUOUS_DOMAINS: dict[str, dict[str, Any]] = {
    "superposition": {
        "question": (
            "\"Superposition\" appears in multiple subjects. Which one would you like notes for?\n"
            "- **Electrical Circuits** (Superposition Theorem for linear networks)\n"
            "- **Quantum Mechanics** (Quantum state superposition & measurement)\n"
            "- **Waves & Optics** (Wave interference & principle of superposition)\n"
            "- **Signals & Systems** (Linearity & superposition property)"
        ),
        "contexts": {
            "electrical circuits": {"circuit", "circuits", "resistor", "voltage", "electric current", "mesh current", "branch current", "alternating current", "direct current", "thevenin", "norton", "kvl", "kcl", "dc", "ac", "electrical", "network", "theorem", "eee", "ece"},
            "quantum mechanics": {"quantum", "qubit", "qubits", "wavefunction", "hilbert", "ket", "bra", "dirac", "schrodinger", "entanglement", "bloch", "hamiltonian", "photon", "physics"},
            "waves and optics": {"wave", "waves", "interference", "constructive", "destructive", "standing", "diffraction", "optics", "acoustic", "sound", "amplitude", "phase"},
            "signals and systems": {"signal", "signals", "lti", "linear time", "convolution", "impulse", "fourier", "laplace", "system response"},
        },
    },
    "induction": {
        "question": (
            "Did you mean **Electromagnetic Induction** (Faraday's & Lenz's laws) or "
            "**Mathematical Induction** (proof technique)?"
        ),
        "contexts": {
            "electromagnetic induction": {"faraday", "lenz", "magnetic", "flux", "coil", "emf", "electromagnetic", "physics", "induced current", "eddy current", "alternating current", "generator"},
            "mathematical induction": {"proof", "base case", "inductive", "hypothesis", "integer", "math", "mathematics", "discrete", "recurrence"},
        },
    },
    "normalization": {
        "question": (
            "Which meaning of \"Normalization\" should I cover?\n"
            "- **Database Normalization** (1NF, 2NF, 3NF, BCNF)\n"
            "- **Data / ML Feature Scaling** (Min-Max, Z-score, Batch/LayerNorm)\n"
            "- **Quantum / Linear Algebra Vector Normalization**"
        ),
        "contexts": {
            "database normalization": {"database", "sql", "1nf", "2nf", "3nf", "bcnf", "table", "schema", "relational", "dbms", "functional dependency"},
            "ml feature normalization": {"machine learning", "feature", "z-score", "min-max", "batchnorm", "layernorm", "gradient", "dataset", "neural"},
            "vector normalization": {"vector", "norm", "unit vector", "wavefunction", "hilbert", "probability", "eigenstate"},
        },
    },
}


def detect_domain_ambiguity(command: str, context_text: str = "") -> tuple[bool, str, str]:
    """
    Check if a document/notes request contains a materially ambiguous domain term
    that is NOT resolved by the command itself or prior conversation/memory/file context.
    Returns (is_ambiguous, resolved_domain_label, clarification_question).
    """
    cmd_l = (command or "").lower()
    combined_ctx = f"{cmd_l}\n{(context_text or '').lower()}"

    for term, spec in _AMBIGUOUS_DOMAINS.items():
        if not re.search(rf"\b{re.escape(term)}\b", cmd_l):
            continue
        # Check if any domain context already disambiguates the term
        for domain_label, keywords in spec["contexts"].items():
            if any(re.search(rf"\b{re.escape(kw)}\b", combined_ctx) for kw in keywords):
                return False, domain_label, ""
        # Ambiguous and unresolved by context!
        return True, "", spec["question"]

    return False, "", ""


def detect_document_request(command: str, has_attachments: bool = False) -> DocumentRequestSpec | None:
    """
    Identify self-contained Word/PDF document creation or open-Word edit requests
    that can be executed cleanly via the deterministic single-call pipeline
    (skipping multi-turn ReAct tool-calling overhead).
    Returns None if the request involves web search, folder organization, code compilation,
    Excel formulas/charts, PowerPoint slide decks, or reading attachments first.
    """
    cmd = normalize_informal_command(command)
    cmd_l = cmd.lower()

    # Multi-tool / non-prose workflows stay on the full ReAct orchestrator
    multi_tool_signals = (
        "search", "research", "online", "web", "browser", "youtube", "url", "http",
        "organize", "folder", "directory", "compile", "gcc", "g++", "test case",
        "c program", "c++ program", "python script", "screenshot", "whatsapp",
        "excel", "spreadsheet", ".xlsx", "powerpoint", "presentation", ".pptx", "slides",
        "read ", "summarize the file", "from my ", "attached",
    )
    if has_attachments or any(sig in cmd_l for sig in multi_tool_signals):
        return None

    wants_word = bool(
        re.search(r"\b(?:word\s+(?:blank\s+)?doc(?:ument)?|microsoft\s+word|blank\s+word|\.docx)\b", cmd_l)
        or ("word" in cmd_l and any(k in cmd_l for k in ("document", "notes", "report", "essay", "guide", "sheet")))
        or re.search(r"\b(?:create|make|prepare|generate|draft)\s+(?:formatted\s+|detailed\s+|comprehensive\s+|short\s+)?(?:study\s+)?notes\b", cmd_l)
    )
    wants_pdf = bool(re.search(r"\b(?:pdf\s+doc(?:ument)?|create\s+a\s+pdf|save\s+as\s+pdf|\.pdf)\b", cmd_l))
    if not wants_word and not wants_pdf:
        return None

    doc_type = "pdf" if (wants_pdf and not wants_word) else "docx"

    # Distinguish editing an already-open active Word document vs creating/opening a new blank one
    edit_active_word = bool(
        re.search(r"\b(?:currently\s+open|already\s+open|active\s+word|existing\s+open)\s+(?:word\s+)?doc(?:ument)?\b", cmd_l)
        or (re.search(r"\b(?:into|to)\s+(?:my|the)\s+open\s+word\b", cmd_l))
    ) and "blank" not in cmd_l

    open_app = bool(re.search(r"\b(?:open|launch|show|display)\b", cmd_l))

    style = "notes"
    if "report" in cmd_l:
        style = "report"
    elif "essay" in cmd_l:
        style = "essay"
    elif "summary" in cmd_l:
        style = "summary"

    length = "medium"
    if any(k in cmd_l for k in ("detailed", "comprehensive", "in-depth", "thorough", "complete", "monograph", "1500", "long")):
        length = "long"
    elif any(k in cmd_l for k in ("short", "brief", "concise", "quick")):
        length = "short"

    # Extract explicit filename if provided (e.g. "named foo.docx" or "Documents/foo.docx")
    filename_hint = ""
    m_file = re.search(r"([A-Za-z0-9_\-./\\:]+\.(?:docx|pdf))\b", cmd, re.IGNORECASE)
    if m_file:
        filename_hint = m_file.group(1)

    # Extract clean topic text (strip explicit file paths and wrapper phrasing)
    topic = cmd
    if filename_hint:
        topic = re.sub(
            rf"(?:\b(?:named|called|at|saved\s+(?:at|to|as)|to)\s+)?{re.escape(filename_hint)}\b",
            " ",
            topic,
            flags=re.IGNORECASE,
        )
    topic = re.sub(
        r"^(?:can\s+you\s+|could\s+you\s+|please\s+)?(?:open|create|make|prepare|generate|write|draft)\s+",
        "",
        topic,
        flags=re.IGNORECASE,
    )
    topic = re.sub(
        r"\b(?:a\s+)?(?:microsoft\s+)?(?:word\s+)?(?:blank\s+)?(?:word\s+)?(?:document|doc|pdf|file)\b",
        " ",
        topic,
        flags=re.IGNORECASE,
    )
    topic = re.sub(
        r"\b(?:and\s+)?(?:inside\s+(?:the\s+)?(?:it|document)?\s*)?(?:add|write|put|include|create|generate)?\s*"
        r"(?:detailed|comprehensive|formatted|short|brief)?\s*(?:notes|report|summary|essay)?\s*"
        r"(?:for|on|about|regarding|of)?\b",
        " ",
        topic,
        flags=re.IGNORECASE,
    )
    topic = re.sub(r"\btopic\b\s*[?!.]*$", "", topic, flags=re.IGNORECASE)
    topic = re.sub(r"\s+", " ", topic).strip(" .?!,:;-")
    if len(topic) < 3:
        topic = cmd.strip(" .?!")

    return DocumentRequestSpec(
        doc_type=doc_type,
        topic=topic,
        style=style,
        length=length,
        open_app=open_app,
        edit_active_word=edit_active_word,
        filename_hint=filename_hint,
    )


# ── Smart Descriptive Filenames ───────────────────────────────────────────────

_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_FILENAME_FILLER = {
    "a", "an", "the", "and", "or", "then", "that", "this", "for", "on", "of",
    "about", "regarding", "into", "inside", "with", "using", "concept", "topic",
    "word", "blank", "blanked", "document", "doc", "docx", "pdf", "powerpoint",
    "pptx", "excel", "xlsx", "presentation", "spreadsheet", "can", "you", "could",
    "please", "create", "make", "open", "generate", "write", "add", "detailed",
    "comprehensive", "formatted", "file", "ms", "microsoft",
}


def generate_smart_filename(
    topic: str = "",
    title: str = "",
    doc_type: str = "docx",
    style: str = "",
) -> str:
    """
    Build a clean, concise, Windows-safe descriptive filename from document title/topic.
    Never emits awkward command fragments like 'word_then_a_blanked_notes.docx'.
    """
    ext = "." + str(doc_type or "docx").lstrip(".").lower()
    raw_src = (title or "").strip()
    if not raw_src or raw_src.lower() in ("document", "notes", "presentation", "spreadsheet", "report", "title"):
        raw_src = topic or "Document"

    # Keep before subtitle colon if crisp, else take primary clause
    primary = raw_src.split(":", 1)[0].strip() if len(raw_src.split(":", 1)[0].split()) >= 2 else raw_src
    tokens = re.findall(r"[A-Za-z0-9]+", primary)
    st = (style or "").lower()
    style_nouns = {"notes", "note", "report", "summary", "essay", "guide"} if st in ("notes", "report", "summary", "guide") else set()
    meaningful = [t for t in tokens if t.lower() not in _FILENAME_FILLER and t.lower() not in style_nouns and len(t) > 1]
    if not meaningful:
        meaningful = [t for t in tokens if t.lower() not in _FILENAME_FILLER and len(t) > 1][:5] or [t for t in tokens if len(t) > 1][:5] or ["Document"]

    words_out: list[str] = []
    for t in meaningful[:6]:
        words_out.append(t if t.isupper() and len(t) <= 5 else t.capitalize())

    suffix_tag = ""
    if st in ("notes", "report", "summary", "guide") and not any(w.lower() in st or st in w.lower() for w in words_out):
        suffix_tag = f"_{st.capitalize()}"
    elif doc_type == "pptx" and "presentation" not in "_".join(words_out).lower():
        suffix_tag = "_Presentation"

    stem = "_".join(words_out) + suffix_tag
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", stem).strip("._ ")
    if len(stem) > 54:
        parts = stem[:54].rsplit("_", 1)
        stem = parts[0] if len(parts[0]) >= 12 else stem[:54].rstrip("_")
    if stem.upper() in _WINDOWS_RESERVED_NAMES or not stem:
        stem = f"ARIA_{stem or 'Document'}"
    return f"{stem}{ext}"


# ── Named Entity Extraction & Contextual Resolution ───────────────────────────

_KNOWN_BROWSER_NAMES = {
    "google chrome": "Google Chrome",
    "chrome": "Google Chrome",
    "microsoft edge": "Microsoft Edge",
    "edge": "Microsoft Edge",
    "firefox": "Mozilla Firefox",
}
_KNOWN_SERVICE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:youtube\.com|youtube|yt)\b", re.IGNORECASE), "YouTube"),
    (re.compile(r"\b(?:spotify\.com|spotify)\b", re.IGNORECASE), "Spotify"),
    (re.compile(r"\b(?:wikipedia\.org|wikipedia)\b", re.IGNORECASE), "Wikipedia"),
    (re.compile(r"\b(?:github\.com|github)\b", re.IGNORECASE), "GitHub"),
]


def extract_named_entities(command: str) -> list[NamedEntity]:
    """
    Extract named entities from user command while preserving exact raw strings
    (never expanding proper nouns/acronyms like 'MJO' without explicit evidence).
    """
    cmd = (command or "").strip()
    cmd_l = cmd.lower()
    entities: list[NamedEntity] = []
    seen: set[tuple[str, str]] = set()

    def _add(raw: str, etype: str, clue: str = "", preserve: bool = True) -> None:
        clean = raw.strip(" .?!\"'`")
        if not clean:
            return
        k = (clean.lower(), etype)
        if k not in seen:
            seen.add(k)
            entities.append(NamedEntity(raw_text=clean, entity_type=etype, context_clue=clue, preserve_exact=preserve))

    # 1. Explicit @handle
    for m in re.finditer(r"(?:youtube\.com/|channel\s+)(@[A-Za-z0-9_.\-]+)", cmd, re.IGNORECASE):
        _add(m.group(1), "youtube_channel", "YouTube handle")

    # 2. "... from <NAME> YouTube channel" / "<NAME> channel" / "search YouTube for <NAME>"
    chan_patterns = [
        re.compile(r"(?:from|by|of|on)\s+([A-Za-z0-9][A-Za-z0-9 &._\-]{0,45}?)\s+(?:youtube|yt)\s+channel\b", re.IGNORECASE),
        re.compile(r"(?:youtube|yt)\s+channel\s+(?:named\s+|called\s+)?([A-Za-z0-9][A-Za-z0-9 &._\-]{0,45}?)(?:\s+and|\s+on|\s*$)", re.IGNORECASE),
        re.compile(r"(?:from|by|channel)\s+([A-Za-z0-9][A-Za-z0-9 &._\-]{1,40}?)\s+on\s+youtube\b", re.IGNORECASE),
        re.compile(r"\bsearch\s+(?:youtube|yt)\s+for\s+([A-Za-z0-9][A-Za-z0-9 &._\-]{1,45}?)(?:\s+and\b|\s+to\b|\s*$)", re.IGNORECASE),
        re.compile(r"\b(?:search|find|look\s+up)\s+(?:for\s+)?([A-Za-z0-9][A-Za-z0-9 &._\-]{1,45}?)\s+on\s+youtube\b", re.IGNORECASE),
        re.compile(r"\bplay\s+(?:a\s+)?(?:video|song|music|track)\s+(?:called|named|titled)?\s*(.+?)\s+(?:on\s+youtube|from\s+youtube)\b", re.IGNORECASE),
    ]
    for pat in chan_patterns:
        m = pat.search(cmd)
        if m:
            candidate = re.sub(r"^(?:a\s+video\s+from|the\s+|channel\s+)", "", m.group(1).strip(), flags=re.IGNORECASE).strip()
            if candidate and candidate.lower() not in ("youtube", "chrome", "a video", "video"):
                etype = "media_title" if "called" in pat.pattern or "song" in pat.pattern else "youtube_channel"
                _add(candidate, etype, "explicit creator/media phrase")

    # 3. Services & URLs
    for pat, svc in _KNOWN_SERVICE_PATTERNS:
        if pat.search(cmd):
            _add(svc, "service", "target platform")
    for m in re.finditer(r"https?://[^\s<>\"']+", cmd, re.IGNORECASE):
        _add(m.group(0), "url", "explicit URL")

    # 4. Applications with disambiguation
    for key, canon in _KNOWN_BROWSER_NAMES.items():
        if re.search(rf"\b{re.escape(key)}\b", cmd_l):
            _add(canon, "application", "browser application")

    # Contextual disambiguation for polysemous nouns (Apple, Python, Java, Rust, Word)
    if re.search(r"\bpython\b", cmd_l):
        if re.match(r"^(?:please\s+)?(?:open|launch|start)\s+python\b", cmd_l):
            _add("Python", "application", "open application command")
        elif not any(w in cmd_l for w in ("snake", "reptile", "species", "zoo")):
            _add("Python", "programming_language", "coding/CS context")

    if re.search(r"\bjava\b", cmd_l):
        if any(w in cmd_l for w in ("island", "indonesia", "jakarta", "geography", "coffee", "volcano")):
            _add("Java", "location_or_coffee", "geographical/coffee context")
        else:
            _add("Java", "programming_language", "software context")

    if re.search(r"\brust\b", cmd_l):
        if any(w in cmd_l for w in ("iron", "corrosion", "oxid", "metal", "paint")):
            _add("rust", "chemical_corrosion", "materials/chemistry context")
        else:
            _add("Rust", "programming_language", "programming context")

    if re.search(r"\bapple\b", cmd_l):
        if any(w in cmd_l for w in ("fruit", "pie", "tree", "juice", "nutrition", "orchard", "eat")):
            _add("apple", "fruit", "culinary/botanical context")
        else:
            _add("Apple", "company_technology", "tech context")

    if re.search(r"\bword\b", cmd_l) and any(w in cmd_l for w in ("document", "microsoft word", "ms word", "blank word", ".docx")):
        _add("Microsoft Word", "application", "document context")

    return entities


# ── Conversational Context Resolution & Output-Delivery Contracts ────────────

_ANAPHORIC_REF_RE = re.compile(
    r"\b(?:this\s+stuff|this\s+concept|that\s+concept|this\s+topic|that\s+topic|"
    r"that\s+formula|this\s+formula|this\s+equation|that\s+equation|"
    r"same\s+graph|same\s+plot|for\s+this|for\s+it|of\s+this|of\s+it|about\s+it|"
    r"show\s+it|plot\s+it|graph\s+it|visuali[sz]e\s+it|draw\s+it|"
    r"render\s+(?:the\s+|this\s+|that\s+)?graph)\b",
    re.IGNORECASE,
)

_UNDERSPECIFIED_VISUAL_RE = re.compile(
    r"^(?:please\s+|can\s+you\s+)?(?:plot|graph|draw|visuali[sz]e|render|show)\s+"
    r"(?:an?\s+)?(?:example\s+)?(?:graph|chart|plot|curve|diagram|waveform|figure)\s*"
    r"(?:(?:for|of|about)\s+(?:this|that|it)(?:\s+(?:stuff|topic|concept|one))?)?"
    r"(?:\s+(?:in\s+(?:the\s+)?chat|here|please))?(?:\s*,?\s*(?:i\s+don'?t\s+want\s+code|no\s+code))?[?!. ]*$",
    re.IGNORECASE,
)

_NO_CODE_RE = re.compile(
    r"\b(?:don'?t|do\s+not|doesn'?t|never|without|no)\s+(?:want\s+)?(?:any\s+)?(?:python\s+|matplotlib\s+)?code\b|"
    r"\bnot\s+(?:a\s+)?(?:python(?:\s+code|\s+script)?|code)\b|"
    r"\bonly\s+(?:the\s+|a\s+)?(?:graph|chart|plot|diagram|visual)\b|"
    r"\bjust\s+(?:the\s+|a\s+)?(?:graph|chart|plot|diagram|visual)\b",
    re.IGNORECASE,
)

_CODE_REQ_RE = re.compile(
    r"\b(?:write|give\s+me|show\s+me|generate|create|provide|implement|produce)\s+"
    r"(?:a\s+|an\s+|the\s+|some\s+)?(?:python|c\+\+|c|java|javascript|js|typescript|ts|sql|rust|go|matlab)?\s*"
    r"(?:code|script|program|snippet|implementation|function)\b|"
    r"\b(?:in\s+python|using\s+matplotlib|matplotlib\s+code|numpy\s+code|"
    r"code\s+to\s+(?:plot|compute|solve|implement|graph)|"
    r"and\s+(?:also\s+)?(?:show|give|include|write)\s+(?:the\s+)?(?:python\s+)?code|"
    r"(?:python|c\+\+|javascript)\s+code)\b",
    re.IGNORECASE,
)

_CODE_ONLY_LEAD_RE = re.compile(
    r"^(?:please\s+|can\s+you\s+)?(?:write|give\s+me|show\s+me|generate|create|provide|implement)\s+"
    r"(?:a\s+|an\s+|the\s+)?(?:python|c\+\+|c|java|javascript|sql|rust|go|matlab)?\s*"
    r"(?:code|script|program|function|implementation)\b",
    re.IGNORECASE,
)

_EXPLICIT_SUBJECT_HINT_RE = re.compile(
    r"\b(?:fourier|sin|cos|tan|exp|log|ln|sqrt|parabola|gaussian|normal\s+distribution|"
    r"bst|binary\s+search|linked\s+list|avl|hash\s+table|pipeline|memory\s+hierarchy|"
    r"stack|queue|heap|merge\s+sort|quicksort|sort|quadratic|cubic|linear|sigmoid|"
    r"sawtooth|triangle|square\s+wave|pulse|convolution|bar\s+chart|pie\s+chart|"
    r"scatter\s+plot|histogram|compound\s+interest|unit\s+converter|percentage)\b",
    re.IGNORECASE,
)


def _extract_subject_from_turn(text: str) -> str:
    """Clean conversational filler from a turn string to recover its core topic."""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s or _ANAPHORIC_REF_RE.search(s) or _UNDERSPECIFIED_VISUAL_RE.match(s):
        return ""
    # Explicit [Topic: foo] markers from memory/database.py
    m_tag = re.search(r"\[Topic:\s*([^\]]+)\]", s, re.IGNORECASE)
    if m_tag:
        return m_tag.group(1).strip(" .,!?;:")
    topic = re.sub(
        r"^(?:can\s+you\s+|could\s+you\s+|please\s+|tell\s+me\s+(?:and\s+)?|"
        r"explain\s+(?:to\s+)?me\s+|explain\s+|help\s+me\s+understand\s+|"
        r"teach\s+me\s+|what\s+is\s+|what\s+are\s+|plot\s+|graph\s+|draw\s+|visuali[sz]e\s+)+",
        "",
        s,
        flags=re.IGNORECASE,
    )
    topic = re.sub(r"^(?:the\s+)?concept\s+of\s+", "", topic, flags=re.IGNORECASE)
    topic = re.sub(
        r"\s+(?:with\s+the\s+help\s+of\s+.*|using\s+equations\s+and\s+graphs.*|"
        r"with\s+equations\s+and\s+graphs.*|in\s+the\s+most\s+simple\s+way.*|i\s+want\s+to\s+understand.*)$",
        "",
        topic,
        flags=re.IGNORECASE,
    ).strip(" .,!?;:")
    if not topic or topic.lower() in ("this", "that", "it", "this stuff", "assistant", "user", "system"):
        return ""
    return topic[:100]


def resolve_contextual_topic(command: str, context_text: str = "") -> str:
    """Resolve anaphoric follow-ups ('this stuff', 'same graph', 'plot an example') from thread context."""
    cmd = (command or "").strip()
    if not cmd or not (context_text or "").strip():
        return ""

    needs_context = bool(
        _ANAPHORIC_REF_RE.search(cmd)
        or _UNDERSPECIFIED_VISUAL_RE.match(cmd)
        or (
            re.search(r"\b(?:plot|graph|draw|visuali[sz]e|interactive|render|slider)\b", cmd, re.IGNORECASE)
            and not _EXPLICIT_SUBJECT_HINT_RE.search(cmd)
            and "=" not in cmd
        )
    )
    if not needs_context:
        return ""

    lines = [ln.strip() for ln in context_text.splitlines() if ln.strip()]
    # 1. Highest priority: explicit [Topic: ...] tag injected by get_selective_prompt_context
    for ln in reversed(lines):
        m_tag = re.search(r"\[Topic:\s*([^\]]+)\]", ln, re.IGNORECASE)
        if m_tag:
            cand = m_tag.group(1).strip(" .,!?;:")
            if cand and cand.lower() not in ("this stuff", "this", "it"):
                return cand

    # 2. Prior user turns (newest first, skipping greetings and other anaphoric follow-ups)
    for ln in reversed(lines):
        m_usr = re.match(r"^(?:-\s*)?(?:user|you)\s*:\s*(.+)$", ln, re.IGNORECASE)
        if m_usr:
            cand = _extract_subject_from_turn(m_usr.group(1))
            if cand and len(cand.split()) <= 10:
                return cand

    # 3. Prior assistant lines mentioning concrete subjects
    for ln in reversed(lines):
        m_hit = _EXPLICIT_SUBJECT_HINT_RE.search(ln)
        if m_hit:
            if "fourier" in ln.lower():
                return "Fourier Series"
            return m_hit.group(0).strip()

    return ""


def classify_deliverables(
    command: str,
    resolved_topic: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> tuple[list[DeliverableSpec], bool, str, bool]:
    """
    Classify exact user-expected deliverables rather than relying on subject keywords alone.
    Returns (deliverables, code_requested, clean_topic, code_only_visual).
    """
    cmd = (command or "").strip()
    low = cmd.lower()
    eff_low = f"{low} {(resolved_topic or '').lower()}".strip()
    att_exts = {
        Path(str(a.get("path") or a.get("name") or "")).suffix.lower()
        for a in (attachments or [])
    }

    explicit_no_code = bool(_NO_CODE_RE.search(low))
    code_requested = (not explicit_no_code) and bool(_CODE_REQ_RE.search(low))

    wants_inline_too = bool(
        re.search(r"\b(?:and\s+(?:also\s+)?(?:plot|render|show|display|draw)|in\s+(?:the\s+)?chat|visual\s+graph|using\s+equations\s+and\s+graphs)\b", low)
    )
    code_only_visual = bool(code_requested and _CODE_ONLY_LEAD_RE.search(low) and not wants_inline_too)

    is_interactive = bool(
        re.search(r"\b(?:interactive|slider|sliders|adjust\w*|explorer|calculator|simulator|stepper|live\s+demo|tune|dynamic|manipulate)\b", eff_low)
        and (
            re.search(r"\b(?:interactive|slider|sliders|adjust\w*|explorer|calculator|simulator|stepper|live\s+demo|tune|dynamic|manipulate)\b", low)
            or bool(resolved_topic)
        )
    )
    is_comparison = (
        (not code_only_visual)
        and bool(re.search(r"\b(?:compare|versus|\bvs\.?\b|difference\s+between|comparison\s+of|trade[\s\-]?offs?\s+between)\b", low))
        and not any(w in low for w in ("word", ".docx", ".pptx", ".pdf"))
        and not re.search(r"\b(?:plot|graph|sine|cosine|fourier|waveform|curve|x\^|sin\(|cos\()\b", low)
    )
    is_quiz = (not code_only_visual) and bool(
        re.search(r"\b(?:quiz|mcq|test\s+me|practice\s+questions?|multiple\s+choice|check\s+my\s+understanding)\b", low)
    )
    is_flashcards = (not code_only_visual) and bool(
        re.search(r"\b(?:flash\s*cards?|study\s+cards?|revision\s+cards?|revise\s+with\s+cards)\b", low)
    )
    is_flowchart = bool(re.search(r"\b(?:flowchart|flow\s+chart|decision\s+tree|process\s+flow|workflow\s+diagram)\b", eff_low))
    is_diagram = (not is_flowchart) and bool(
        re.search(
            r"\b(?:diagrams?|architecture\s+diagram|tree\s+structure|binary\s+search\s+tree|\bbst\b|avl\s+tree|"
            r"linked\s+list|hash\s+table|memory\s+hierarchy|cache\s+mapping|cpu\s+pipeline|datapath)\b",
            eff_low,
        )
        or (
            re.search(r"\b(?:illustrate|show\s+(?:the\s+)?structure|draw\s+(?:a\s+)?diagram)\b", low)
            and bool(re.search(r"\b(?:stack|queue|heap|tree|list|pipeline|cache|memory|network)\b", eff_low))
        )
    )
    has_spreadsheet_att = bool(att_exts & {".xlsx", ".csv"})
    has_image_att = bool(att_exts & {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})
    is_data_chart = bool(
        re.search(r"\b(?:bar\s+chart|pie\s+chart|donut\s+chart|line\s+chart|scatter\s+plot|histogram|data\s+chart)\b", low)
        or (re.search(r"\bchart\b", low) and not re.search(r"\b(?:flow\s*chart|fourier|sine|cosine|waveform)\b", eff_low))
        or (has_spreadsheet_att and re.search(r"\b(?:plot|chart|graph|visuali[sz]e|trend|breakdown|spend|sales|metrics?)\b", low))
    )
    is_image_gallery = bool(
        has_image_att
        and not any(w in low for w in ("word", ".docx", ".pptx", ".pdf"))
        and re.search(r"\b(?:show|display|preview|view|open|inspect|gallery|zoom|image|photo|picture|diagram|screenshot)\b", low)
    )
    is_math_graph = (not code_only_visual) and (not is_flowchart) and (not is_data_chart) and bool(
        re.search(r"\b(?:plots?|plotting|graphs?|curves?|waveforms?|harmonics|spectrum|visuali[sz]e)\b", low)
        or re.search(r"\b(?:draw|render)\s+(?:a\s+|an\s+|the\s+)?(?:example\s+)?(?:graph|plot|curve|wave|function|distribution|signal)\b", low)
        or (is_interactive and bool(re.search(r"\b(?:fourier|sine|cosine|wave|parabola|quadratic|cubic|polynomial|exponential|gaussian|normal|function|curve|equation)\b", eff_low)))
    )

    has_math = bool(re.search(r"\b(?:equations?|formulas?|fourier|integrals?|derivatives?|theorems?|proof|series|solve\s+for)\b", eff_low))
    has_explanation = bool(
        re.search(r"\b(?:explain|understand|why\s+(?:do|to)\s+we\s+use|what\s+is|what\s+are|concept|teach|compare|tutorial|simple\s+way|summary|how\s+does)\b", low)
    )

    deliverables: list[DeliverableSpec] = []
    seen_types: set[str] = set()

    def _add(dtype: str, required: bool = True, detail: str = "") -> None:
        if dtype not in seen_types:
            seen_types.add(dtype)
            deliverables.append(DeliverableSpec(type=dtype, required=required, detail=detail))

    if is_interactive:
        _add(DeliverableType.INTERACTIVE_WIDGET, True, "Interactive browser widget")
    if is_image_gallery:
        _add(DeliverableType.IMAGE_GALLERY, True, "Offline local image gallery")
    if is_comparison:
        _add(DeliverableType.COMPARISON, True, "Side-by-side adaptive comparison")
    if is_quiz:
        _add(DeliverableType.QUIZ, True, "Interactive quiz with deterministic grading")
    if is_flashcards:
        _add(DeliverableType.FLASHCARDS, True, "Interactive study flashcards")
    if is_math_graph:
        _add(DeliverableType.MATHEMATICAL_GRAPH, True, "Rendered mathematical / signal plot")
    if is_data_chart:
        _add(DeliverableType.DATA_CHART, True, "Rendered data chart")
    if is_flowchart:
        _add(DeliverableType.FLOWCHART, True, "Rendered SVG flowchart")
    if is_diagram:
        _add(DeliverableType.DIAGRAM, True, "Rendered educational diagram")
    if has_math and not code_only_visual:
        _add(DeliverableType.MATHEMATICS, True, "Formatted LaTeX equations")
    if code_requested:
        _add(DeliverableType.SOURCE_CODE, True, "Explicitly requested source code")
    if has_explanation or not deliverables:
        _add(DeliverableType.MARKDOWN, required=has_explanation or not deliverables, detail="Clear Markdown prose explanation")
    elif any(d.type in VISUAL_DELIVERABLE_TYPES for d in deliverables):
        # Provide brief contextual explanation alongside requested visuals
        _add(DeliverableType.MARKDOWN, required=False, detail="Supporting explanation of the visualization")

    clean_topic = resolved_topic or _extract_subject_from_turn(cmd) or cmd[:80]
    return deliverables, code_requested, clean_topic, code_only_visual


# ── ARIA Canvas Deterministic Request Detection ───────────────────────────────


def _parse_compound_interest_params(cmd: str) -> dict[str, float]:
    """Extract numeric principal, annual rate %, and years when explicitly provided in prompt."""
    low = (cmd or "").lower()
    params: dict[str, float] = {"principal": 10000.0, "rate": 7.5, "years": 10.0, "compounds_per_year": 12.0}
    m_rate = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent\b)", low)
    if m_rate:
        params["rate"] = max(0.01, min(100.0, float(m_rate.group(1))))
    m_yr = re.search(r"(\d+(?:\.\d+)?)\s*(?:years?|yrs?)\b", low)
    if m_yr:
        params["years"] = max(1.0, min(100.0, float(m_yr.group(1))))
    m_prin = re.search(r"(?:on|of|principal\s*(?:of|=)?|\$|₹|inr|usd)\s*(\d[\d,]*(?:\.\d+)?)\b", low)
    if m_prin:
        val = float(m_prin.group(1).replace(",", ""))
        if val > 0:
            params["principal"] = val
    return params


def _extract_local_image_gallery(attachments: list[dict[str, Any]] | None, low: str) -> dict[str, Any] | None:
    """Build an offline image_gallery payload pointing strictly to local attached images."""
    if not attachments or any(w in low for w in ("word", ".docx", ".pptx", ".pdf")):
        return None
    img_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
    imgs: list[dict[str, str]] = []
    for att in attachments[:12]:
        raw_p = str(att.get("path") or "").strip()
        name = str(att.get("name") or (Path(raw_p).name if raw_p else "")).strip()
        if not raw_p:
            continue
        p = Path(raw_p)
        if p.suffix.lower() in img_exts and p.exists() and p.is_file():
            imgs.append({"path": str(p.resolve()), "name": name or p.name, "caption": f"Local file: {name or p.name}"})
    if not imgs:
        return None
    if not re.search(r"\b(?:show|display|preview|view|open|inspect|gallery|zoom|image|photo|picture|diagram|screenshot)\b", low):
        return None
    return {
        "component": {
            "version": 1,
            "type": "image_gallery",
            "title": imgs[0]["name"] if len(imgs) == 1 else f"Attached Images ({len(imgs)})",
            "data": {"title": imgs[0]["name"] if len(imgs) == 1 else "Attached Local Images", "images": imgs},
        },
        "response_mode": ResponseMode.MIXED_RICH,
    }


def _to_clean_float(val: Any) -> float | None:
    """Parse spreadsheet numeric cells including currency/comma formatting."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    txt = str(val).strip()
    if not txt:
        return None
    cleaned = re.sub(r"[$₹€£,\s%]", "", txt)
    try:
        return float(cleaned)
    except ValueError:
        return None


def _read_tabular_rows(path: Path) -> list[list[Any]]:
    """Read bounded rows from local .csv or .xlsx spreadsheet."""
    ext = path.suffix.lower()
    if ext == ".csv":
        with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
            return [r for idx, r in enumerate(csv.reader(fh)) if idx < 50 and any(str(c).strip() for c in r)]
    if ext == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            return [list(r) for idx, r in enumerate(ws.iter_rows(values_only=True)) if idx < 50 and any(c is not None and str(c).strip() for c in r)]
        finally:
            wb.close()
    return []


def _build_chart_from_spreadsheet_attachment(attachments: list[dict[str, Any]] | None, low: str) -> dict[str, Any] | None:
    """Build exact data_chart + measured metric_summary components from an attached .xlsx or .csv file."""
    if not attachments or not re.search(r"\b(?:plot|chart|bar|line|pie|donut|scatter|graph|visuali[sz]e|trend|breakdown|metrics?|summary)\b", low):
        return None
    target_path: Path | None = None
    for att in attachments[:4]:
        p = Path(str(att.get("path") or ""))
        if p.suffix.lower() in (".xlsx", ".csv") and p.exists() and p.is_file():
            target_path = p
            break
    if target_path is None:
        return None

    rows = _read_tabular_rows(target_path)
    if len(rows) < 2:
        return None

    headers = [str(h if h is not None else f"Col {i+1}").strip() for i, h in enumerate(rows[0])]
    data_rows = rows[1:41]
    label_col = 0
    for ci in range(len(headers)):
        nums = sum(1 for r in data_rows if ci < len(r) and _to_clean_float(r[ci]) is not None)
        if nums == 0:
            label_col = ci
            break

    labels = [str(r[label_col] if label_col < len(r) and r[label_col] is not None else f"Row {idx+1}").strip()[:40] for idx, r in enumerate(data_rows)]
    series: list[dict[str, Any]] = []
    for ci, h in enumerate(headers):
        if ci == label_col:
            continue
        vals: list[float] = []
        valid_cnt = 0
        for r in data_rows:
            nv = _to_clean_float(r[ci] if ci < len(r) else None)
            if nv is not None:
                valid_cnt += 1
            vals.append(round(nv, 4) if nv is not None else 0.0)
        if valid_cnt >= max(1, len(data_rows) // 2):
            series.append({"name": h or f"Series {len(series)+1}", "values": vals})
            if len(series) >= 4:
                break
    if not series:
        return None

    ctype = "bar_chart"
    if "donut" in low:
        ctype = "donut_chart"
    elif "pie" in low:
        ctype = "pie_chart"
    elif "line" in low or "trend" in low:
        ctype = "line_chart"
    elif "scatter" in low:
        ctype = "scatter_plot"

    chart_comp = {
        "version": 1,
        "type": ctype,
        "title": f"{target_path.stem.replace('_', ' ').title()} ({ctype.replace('_', ' ').title()})",
        "data": {
            "title": f"Chart from {target_path.name}",
            "labels": labels,
            "series": series,
            "x_label": headers[label_col] if label_col < len(headers) else "Category",
            "y_label": series[0]["name"],
            "source_note": f"Exact values parsed from {target_path.name} ({len(labels)} rows)",
        },
    }
    components: list[dict[str, Any]] = [chart_comp]
    primary_vals = series[0]["values"]
    if primary_vals:
        tot = sum(primary_vals)
        peak_idx = max(range(len(primary_vals)), key=lambda i: primary_vals[i])
        components.append({
            "version": 1,
            "type": "metric_summary",
            "title": f"Measured Summary — {series[0]['name']}",
            "data": {
                "title": f"Measured Summary — {target_path.name}",
                "metrics": [
                    {"label": f"Total {series[0]['name']}", "value": round(tot, 2), "basis": "measured", "note": f"Across {len(primary_vals)} rows"},
                    {"label": "Average", "value": round(tot / len(primary_vals), 2), "basis": "measured"},
                    {"label": "Peak Item", "value": labels[peak_idx], "unit": str(round(primary_vals[peak_idx], 2)), "percent": 100.0 if tot > 0 else 0.0, "basis": "measured"},
                ],
            },
        })
    return {"component": chart_comp, "components": components, "response_mode": ResponseMode.MIXED_RICH}


def _detect_structured_comparison(low: str) -> dict[str, Any] | None:
    """Build deterministic visual side-by-side comparison + diagrams for canonical technical comparisons."""
    if not re.search(r"\b(?:compare|versus|\bvs\.?\b|difference\s+between|comparison\s+of|trade[\s\-]?offs?\s+between)\b", low):
        return None
    if re.search(r"\b(?:plot|graph|sine|cosine|fourier|waveform|curve)\b", low):
        return None

    if "stack" in low and "queue" in low:
        return {
            "component": {
                "version": 1,
                "type": "comparison",
                "title": "Stack vs Queue Comparison",
                "data": {
                    "title": "Stack (LIFO) vs Queue (FIFO)",
                    "summary": "Core linear abstract data types differing strictly by insertion/removal order and pointer geometry.",
                    "items": [
                        {
                            "title": "Stack (LIFO)",
                            "badge": "Last-In, First-Out",
                            "summary": "Elements enter and exit from a single Top end.",
                            "attributes": {
                                "Ordering": "LIFO (Last-In, First-Out)",
                                "Insert / Remove": "push(x) O(1) / pop() O(1)",
                                "Access Point": "Single pointer (Top)",
                                "Primary Uses": "Call stack, undo/redo, DFS traversal",
                            },
                            "pros": ["Cache-friendly contiguous push/pop", "Minimal 1-pointer bookkeeping"],
                            "cons": ["No random middle access without popping"],
                            "diagram": {"kind": "stack", "title": "Stack (LIFO)", "items": ["10", "20", "30 (Top)"]},
                        },
                        {
                            "title": "Queue (FIFO)",
                            "badge": "First-In, First-Out",
                            "summary": "Elements enter at Rear and leave strictly from Front.",
                            "attributes": {
                                "Ordering": "FIFO (First-In, First-Out)",
                                "Insert / Remove": "enqueue(x) O(1) / dequeue() O(1)",
                                "Access Point": "Two pointers (Front & Rear)",
                                "Primary Uses": "CPU scheduling, BFS, I/O buffers",
                            },
                            "pros": ["Preserves fair arrival order", "Lock-free single-producer/consumer queues"],
                            "cons": ["Array-backed FIFO requires ring-buffer wrap-around"],
                            "diagram": {"kind": "queue", "title": "Queue (FIFO)", "items": ["Front: A", "B", "C", "Rear: D"]},
                        },
                    ],
                },
            },
            "response_mode": ResponseMode.COMPARISON,
        }

    if "array" in low and "linked list" in low:
        return {
            "component": {
                "version": 1,
                "type": "comparison",
                "title": "Array vs Linked List Comparison",
                "data": {
                    "title": "Contiguous Array vs Linked List",
                    "summary": "Trade-off between O(1) indexed cache-local lookups and O(1) node insertion without reallocation.",
                    "items": [
                        {
                            "title": "Contiguous Array",
                            "badge": "Fixed / Contiguous Memory",
                            "attributes": {"Indexing": "O(1) random access", "Middle Insert": "O(n) shift", "Cache Locality": "High (spatial locality)"},
                            "diagram": {"kind": "array", "title": "Contiguous Array Memory", "values": [12, 24, 38, 51, 64]},
                        },
                        {
                            "title": "Linked List",
                            "badge": "Pointer-Linked Nodes",
                            "attributes": {"Indexing": "O(n) sequential traversal", "Known-Node Insert": "O(1) pointer update", "Cache Locality": "Low (heap pointers)"},
                            "diagram": {"kind": "linked_list", "title": "Singly Linked List", "items": ["Head: 12", "24", "38", "NULL"]},
                        },
                    ],
                },
            },
            "response_mode": ResponseMode.COMPARISON,
        }
    return None

def _extract_inline_math_expr(cmd: str) -> str:
    """Extract an explicit algebraic expression like 'y = x^3 - 2*x' or 'f(x) = exp(-x)*sin(5*x)'."""
    m = re.search(r"(?:y|f\s*\(\s*[xt]\s*\)|g\s*\(\s*[xt]\s*\))\s*=\s*([A-Za-z0-9_.\s\+\-\*/\^\(\),]{2,90})", cmd, re.IGNORECASE)
    if not m:
        return ""
    expr = m.group(1).strip(" .,;!?")
    # Stop at trailing prose like "from -5 to 5" or "with sliders"
    expr = re.split(r"\s+(?:from|over|for|between|on|with|and\s+(?:explain|show))\b", expr, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    if re.search(r"[a-zA-Z0-9]", expr):
        return expr
    return ""


def _build_interactive_math_widget(cmd: str, low: str, eff_low: str) -> dict[str, Any] | None:
    """Build deterministic generalized `function_explorer` interactive_widget specs for math prompts."""
    from core.canvas_schema import _SAFE_CONSTS, _SAFE_FUNCS, SafeMathExpression

    def _make_explorer(
        title: str,
        expr: str,
        label: str,
        params_spec: list[dict[str, Any]],
        domain: tuple[float, float] = (-10.0, 10.0),
        analysis: str = "general",
        x_label: str = "x",
        y_label: str = "y",
    ) -> dict[str, Any]:
        return {
            "component": {
                "version": 1,
                "type": "interactive_widget",
                "title": title,
                "data": {
                    "widget_type": "function_explorer",
                    "template": "function_explorer",
                    "title": title,
                    "variable": "x",
                    "expression": expr,
                    "expressions": [{"expr": expr, "label": label}],
                    "domain": {"min": domain[0], "max": domain[1]},
                    "x_label": x_label,
                    "y_label": y_label,
                    "sample_count": 240,
                    "analysis": analysis,
                    "parameters": params_spec,
                    "params": {p["id"]: p["default"] for p in params_spec},
                },
            },
            "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
        }

    # Explicit parabola / quadratic explorer (y = ax^2 + bx + c)
    if (
        "parabola" in eff_low
        or "quadratic" in eff_low
        or re.search(r"\ba\s*\*?\s*x\s*(?:\^|\*\*)\s*2", low)
    ):
        return _make_explorer(
            title="Interactive Parabola Explorer",
            expr="a * x^2 + b * x + c",
            label="y = ax² + bx + c",
            params_spec=[
                {"id": "a", "label": "Quadratic Coefficient (a)", "default": 1.0, "min": -5.0, "max": 5.0, "step": 0.1},
                {"id": "b", "label": "Linear Coefficient (b)", "default": 0.0, "min": -10.0, "max": 10.0, "step": 0.5},
                {"id": "c", "label": "Constant / Y-Intercept (c)", "default": 0.0, "min": -10.0, "max": 10.0, "step": 0.5},
            ],
            domain=(-10.0, 10.0),
            analysis="quadratic",
        )

    # Inline explicit equation / formula (supports free parameters e.g. y = a*cos(b*x) + c)
    inline_expr = _extract_inline_math_expr(cmd)
    if inline_expr:
        norm_expr = inline_expr.replace("ln(", "log(").replace("e^x", "exp(x)")
        tokens = re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\b", norm_expr)
        known = _SAFE_FUNCS.keys() | _SAFE_CONSTS.keys() | {"x", "t", "n"}
        free_syms = [t for idx, t in enumerate(tokens) if t not in known and t not in tokens[:idx] and len(t) <= 6][:6]
        if free_syms:
            try:
                SafeMathExpression(norm_expr, extra_vars=set(free_syms))
                ps = [{"id": s, "label": f"Parameter {s}", "default": 1.0 if s != "c" else 0.0, "min": -5.0, "max": 5.0, "step": 0.1} for s in free_syms]
                is_q = {"a", "b", "c"}.issubset(set(free_syms)) and ("x^2" in norm_expr.replace(" ", "") or "x**2" in norm_expr.replace(" ", ""))
                return _make_explorer(
                    title=f"Interactive Explorer: {inline_expr}",
                    expr=norm_expr,
                    label=f"y = {inline_expr}",
                    params_spec=ps,
                    domain=(0.1, 10.0) if ("log(" in norm_expr or "sqrt(" in norm_expr) else (-6.283185, 6.283185),
                    analysis="quadratic" if is_q else "general",
                )
            except Exception:
                pass
        else:
            try:
                SafeMathExpression(norm_expr)
                wrapped = f"A * ({norm_expr}) + c"
                dom = (0.1, 10.0) if ("log(" in norm_expr or "sqrt(" in norm_expr) else (-6.283185, 6.283185)
                if "^3" in norm_expr or "^2" in norm_expr or "exp(" in norm_expr:
                    dom = (-6.0, 6.0)
                return _make_explorer(
                    title=f"Interactive Graph: {inline_expr}",
                    expr=wrapped,
                    label=f"y = A·({inline_expr}) + c",
                    params_spec=[
                        {"id": "A", "label": "Scale Factor (A)", "default": 1.0, "min": -4.0, "max": 4.0, "step": 0.1},
                        {"id": "c", "label": "Vertical Offset (c)", "default": 0.0, "min": -8.0, "max": 8.0, "step": 0.2},
                    ],
                    domain=dom,
                )
            except Exception:
                pass

    if re.search(r"\b(?:cosine|cos\b)", eff_low):
        return _make_explorer(
            title="Interactive Cosine Function Explorer",
            expr="A * cos(w * x + phi) + c",
            label="y = A·cos(ωx + φ) + c",
            params_spec=[
                {"id": "A", "label": "Amplitude (A)", "default": 1.0, "min": -4.0, "max": 4.0, "step": 0.1},
                {"id": "w", "label": "Frequency (ω)", "default": 1.0, "min": 0.2, "max": 5.0, "step": 0.1},
                {"id": "phi", "label": "Phase (φ)", "default": 0.0, "min": -3.14, "max": 3.14, "step": 0.1},
                {"id": "c", "label": "Vertical Shift (c)", "default": 0.0, "min": -4.0, "max": 4.0, "step": 0.2},
            ],
            domain=(-6.283185, 6.283185),
        )
    if any(k in eff_low for k in ("sine wave", "frequency and phase", "amplitude", "sine", "sin wave", "wave")):
        return _make_explorer(
            title="Interactive Wave Explorer",
            expr="A * sin(f * x + phi) + c",
            label="y = A·sin(fx + φ) + c",
            params_spec=[
                {"id": "A", "label": "Amplitude (A)", "default": 1.0, "min": 0.1, "max": 4.0, "step": 0.1},
                {"id": "f", "label": "Frequency (f)", "default": 1.0, "min": 0.2, "max": 5.0, "step": 0.1},
                {"id": "phi", "label": "Phase (φ)", "default": 0.0, "min": -3.14, "max": 3.14, "step": 0.1},
                {"id": "c", "label": "Offset (c)", "default": 0.0, "min": -3.0, "max": 3.0, "step": 0.2},
            ],
            domain=(-6.283185, 6.283185),
        )
    if any(k in eff_low for k in ("normal distribution", "gaussian", "bell curve")):
        return _make_explorer(
            title="Interactive Normal Distribution Explorer",
            expr="normpdf(x, mu, sigma)",
            label="N(μ, σ²)",
            params_spec=[
                {"id": "mu", "label": "Mean (μ)", "default": 0.0, "min": -3.0, "max": 3.0, "step": 0.1},
                {"id": "sigma", "label": "Std Dev (σ)", "default": 1.0, "min": 0.3, "max": 2.5, "step": 0.1},
            ],
            domain=(-5.0, 5.0),
            y_label="p(x)",
        )
    if "exponential" in eff_low or "exp(" in low:
        return _make_explorer(
            title="Interactive Exponential Function Explorer",
            expr="a * exp(k * x) + c",
            label="y = a·exp(kx) + c",
            params_spec=[
                {"id": "a", "label": "Initial Scale (a)", "default": 1.0, "min": -3.0, "max": 3.0, "step": 0.1},
                {"id": "k", "label": "Growth / Decay Rate (k)", "default": 0.5, "min": -2.0, "max": 2.0, "step": 0.1},
                {"id": "c", "label": "Asymptote Shift (c)", "default": 0.0, "min": -4.0, "max": 4.0, "step": 0.2},
            ],
            domain=(-4.0, 4.0),
        )
    if "cubic" in eff_low or "polynomial" in eff_low:
        return _make_explorer(
            title="Interactive Polynomial Function Explorer",
            expr="a * x^3 + b * x^2 + c * x + d",
            label="y = ax³ + bx² + cx + d",
            params_spec=[
                {"id": "a", "label": "Cubic (a)", "default": 1.0, "min": -3.0, "max": 3.0, "step": 0.1},
                {"id": "b", "label": "Quadratic (b)", "default": 0.0, "min": -5.0, "max": 5.0, "step": 0.25},
                {"id": "c", "label": "Linear (c)", "default": -2.0, "min": -6.0, "max": 6.0, "step": 0.25},
                {"id": "d", "label": "Constant (d)", "default": 0.0, "min": -6.0, "max": 6.0, "step": 0.25},
            ],
            domain=(-4.0, 4.0),
        )
    return None


def detect_canvas_request(
    command: str,
    resolved_topic: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """
    Detect mathematical plotting, data visualization, educational SVG diagram,
    flowchart, structured comparison, local attachments, or interactive widget
    intent cleanly so numerical curves and adaptive modules are synthesized
    deterministically rather than hallucinated.
    """
    from core.canvas_schema import SafeMathExpression, compute_fourier_series

    cmd = (command or "").strip()
    low = cmd.lower()
    topic_low = (resolved_topic or "").lower()
    eff_low = f"{low} {topic_low}".strip()

    # Negative guard: pure "Write Python code to plot X" without inline visual request
    if _CODE_REQ_RE.search(low) and _CODE_ONLY_LEAD_RE.search(low) and not _NO_CODE_RE.search(low):
        if not re.search(r"\b(?:and\s+(?:also\s+)?(?:plot|render|show\s+(?:the\s+)?graph)|in\s+(?:the\s+)?chat|using\s+equations\s+and\s+graphs)\b", low):
            return None

    # 0. Attached Local Images & Spreadsheets (strictly offline, exact values)
    img_req = _extract_local_image_gallery(attachments, low)
    if img_req is not None:
        return img_req
    sheet_req = _build_chart_from_spreadsheet_attachment(attachments, low)
    if sheet_req is not None:
        return sheet_req

    # Keep adaptive study/quiz/flashcard/timeline generation routed to tool/JSON synthesis
    if re.search(r"\b(?:quiz|mcq|test\s+me|practice\s+questions?|multiple\s+choice|flash\s*cards?|study\s+cards?|revision\s+cards?)\b", low):
        return None

    # Canonical visual side-by-side comparisons (e.g. Stack vs Queue with inline SVG diagrams)
    cmp_req = _detect_structured_comparison(low)
    if cmp_req is not None:
        return cmp_req

    # 1. Interactive Calculators, Fourier Explorer & Educational Demos
    is_interactive_req = any(
        w in low for w in ("interactive", "slider", "sliders", "adjust", "explorer", "live", "tune", "demo", "widget", "dynamic", "manipulate")
    )
    if "fourier" in eff_low and is_interactive_req:
        wf = "sawtooth" if "sawtooth" in eff_low else ("triangle" if "triangle" in eff_low else ("pulse" if "pulse" in eff_low else "square"))
        return {
            "component": {
                "version": 1,
                "type": "interactive_demo",
                "title": "Interactive Fourier Series Explorer",
                "data": {
                    "template": "fourier_explorer",
                    "params": {"waveform": wf, "harmonics": 5, "frequency": 1.0, "amplitude": 1.0},
                },
            },
            "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
        }
    if is_interactive_req:
        math_widget = _build_interactive_math_widget(cmd, low, eff_low)
        if math_widget is not None:
            return math_widget
    if "compound interest" in eff_low and ("calculator" in low or "interactive" in low or "widget" in low or "calculate" in low):
        return {
            "component": {
                "version": 1,
                "type": "interactive_calculator",
                "title": "Compound Interest Calculator",
                "data": {
                    "template": "compound_interest",
                    "params": _parse_compound_interest_params(cmd),
                },
            },
            "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
        }
    if any(k in eff_low for k in ("unit converter", "unit conversion calculator")):
        return {
            "component": {"version": 1, "type": "interactive_calculator", "title": "Unit Converter", "data": {"template": "unit_converter", "params": {"category": "length", "value": 10}}},
            "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
        }
    if "percentage calculator" in eff_low:
        return {
            "component": {"version": 1, "type": "interactive_calculator", "title": "Percentage Calculator", "data": {"template": "percentage_calculator", "params": {"value": 250, "percent": 15}}},
            "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
        }
    if any(w in low for w in ("interactive", "visualization", "demonstration", "simulator", "stepper")):
        if "binary search" in eff_low:
            return {
                "component": {"version": 1, "type": "interactive_demo", "title": "Interactive Binary Search", "data": {"template": "binary_search_demo", "params": {"array": [10, 20, 30, 40, 50, 60, 70, 80, 90], "target": 40}}},
                "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
            }
        if any(s in eff_low for s in ("insertion sort", "bubble sort", "sorting algorithm", "sorting demo")):
            algo = "bubble" if "bubble" in eff_low else "insertion"
            return {
                "component": {"version": 1, "type": "interactive_demo", "title": f"Interactive {algo.title()} Sort", "data": {"template": "sorting_demo", "params": {"algorithm": algo, "array": [42, 17, 65, 23, 8, 51, 30]}}},
                "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
            }
        if "stack" in eff_low or "queue" in eff_low:
            mode = "queue" if "queue" in eff_low else "stack"
            return {
                "component": {"version": 1, "type": "interactive_demo", "title": f"Interactive {mode.title()} Demo", "data": {"template": "stack_queue_demo", "params": {"mode": mode, "items": [10, 25, 40]}}},
                "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
            }

    # 1b. Deterministic Fourier Series & Periodic Waveform Convergence Graph
    has_visual_cue = bool(
        re.search(r"\b(?:plots?|plotting|graphs?|curves?|waveforms?|harmonics|visuali[sz]e|draw|render|show\s+it|example\s+graph)\b", low)
    )
    if "fourier" in eff_low and has_visual_cue:
        wf = "sawtooth" if "sawtooth" in eff_low else ("triangle" if "triangle" in eff_low else ("pulse" if "pulse" in eff_low else "square"))
        fourier_data = compute_fourier_series(
            waveform=wf,
            harmonics=7,
            frequency=1.0,
            amplitude=1.0,
            x_min=-3.141593,
            x_max=3.141593,
            samples=360,
        )
        return {
            "component": {
                "version": 1,
                "type": "math_graph",
                "title": fourier_data["title"],
                "data": fourier_data,
            },
            "response_mode": ResponseMode.MIXED_RICH if re.search(r"\b(?:explain|understand|equation|concept)\b", low) else ResponseMode.CHART_EXPLANATION,
        }

    # 2. Mathematical Graphs (Explicit equations, trig, Gaussian, exponential, logarithmic, polynomials, damped waves, signals)
    is_plot_req = bool(
        re.search(r"\b(?:plots?|plotting|graphs?|curves?|continuous-time|discrete-time|visuali[sz]e|draw)\b", low)
        or ("normal distribution" in eff_low and any(w in low for w in ("explain", "curve", "show", "draw", "plot")))
    )
    if is_plot_req:
        exprs: list[dict[str, str]] = []
        x_min, x_max, discrete, title, y_lbl = -6.283185, 6.283185, False, "Mathematical Graph", "y"

        inline_expr = _extract_inline_math_expr(cmd)
        if inline_expr:
            norm_expr = inline_expr.replace("ln(", "log(").replace("e^x", "exp(x)")
            try:
                SafeMathExpression(norm_expr)
                exprs.append({"expr": norm_expr, "label": inline_expr})
                title = f"Plot of {inline_expr}"
                if "log(" in norm_expr or "sqrt(" in norm_expr:
                    x_min, x_max = 0.05, 10.0
                elif "^3" in norm_expr or "^2" in norm_expr or "exp(" in norm_expr:
                    x_min, x_max = -4.0, 4.0
            except ValueError:
                pass

        if not exprs:
            if "damped" in eff_low and ("sin" in eff_low or "cos" in eff_low or "oscill" in eff_low):
                fn = "cos" if "cos" in eff_low else "sin"
                exprs.append({"expr": f"exp(-0.25*x)*{fn}(3*x)", "label": f"e^(-0.25x) {fn}(3x)"})
                exprs.append({"expr": "exp(-0.25*x)", "label": "+Envelope e^(-0.25x)"})
                x_min, x_max, title = 0.0, 10.0, "Damped Harmonic Oscillation"
            if "sawtooth" in eff_low:
                fourier_data = compute_fourier_series("sawtooth", harmonics=7, samples=360)
                return {"component": {"version": 1, "type": "math_graph", "title": fourier_data["title"], "data": fourier_data}, "response_mode": ResponseMode.CHART_EXPLANATION}
            if "square wave" in eff_low:
                fourier_data = compute_fourier_series("square", harmonics=7, samples=360)
                return {"component": {"version": 1, "type": "math_graph", "title": fourier_data["title"], "data": fourier_data}, "response_mode": ResponseMode.CHART_EXPLANATION}
            if "triangle wave" in eff_low:
                fourier_data = compute_fourier_series("triangle", harmonics=7, samples=360)
                return {"component": {"version": 1, "type": "math_graph", "title": fourier_data["title"], "data": fourier_data}, "response_mode": ResponseMode.CHART_EXPLANATION}
            if "sin" in eff_low and "damped" not in eff_low:
                exprs.append({"expr": "sin(x)", "label": "sin(x)"})
            if "cos" in eff_low and "damped" not in eff_low:
                exprs.append({"expr": "cos(x)", "label": "cos(x)"})
            if "tan(" in eff_low or "tangent" in eff_low:
                exprs.append({"expr": "tan(x)", "label": "tan(x)"})
            if "sigmoid" in eff_low or "logistic" in eff_low:
                exprs.append({"expr": "1 / (1 + exp(-x))", "label": "sigma(x) = 1/(1+e^-x)"})
                x_min, x_max, title = -6.0, 6.0, "Logistic Sigmoid Function"
            if "normal distribution" in eff_low or "gaussian" in eff_low or "bell curve" in eff_low:
                exprs.append({"expr": "normpdf(x, 0, 1)", "label": "N(0, 1)"})
                x_min, x_max, title, y_lbl = -4.0, 4.0, "Standard Normal Distribution", "f(x)"
            if "exponential decay" in eff_low:
                exprs.append({"expr": "exp(-x)", "label": "e^(-x)"})
                x_min, x_max, title = 0.0, 5.0, "Exponential Decay y = e^(-x)"
            elif "exponential" in eff_low or "e^x" in eff_low or "exp(" in eff_low:
                if not exprs:
                    exprs.append({"expr": "exp(x)", "label": "e^x"})
                    x_min, x_max, title = -2.0, 3.0, "Exponential Curve y = e^x"
            if "logarithm" in eff_low or "log(" in eff_low or "ln(" in eff_low:
                exprs.append({"expr": "log(x)", "label": "ln(x)"})
                x_min, x_max, title = 0.1, 10.0, "Natural Logarithm y = ln(x)"
            if "parabola" in eff_low or "x^2" in eff_low or "x**2" in eff_low or "quadratic" in eff_low:
                exprs.append({"expr": "x^2", "label": "y = x^2"})
                x_min, x_max, title = -5.0, 5.0, "Parabolic Curve y = x^2"
            if "cubic" in eff_low or "x^3" in eff_low:
                exprs.append({"expr": "x^3 - 3*x", "label": "y = x^3 - 3x"})
                x_min, x_max, title = -3.0, 3.0, "Cubic Curve y = x^3 - 3x"
            if "discrete" in eff_low or "sequence" in eff_low:
                discrete = True
                if not exprs:
                    exprs.append({"expr": "0.8^x * step(x)", "label": "x[n] = (0.8)^n u[n]"})
                x_min, x_max, title = -2.0, 14.0, "Discrete-Time Sequence"
        if exprs:
            return {
                "component": {
                    "version": 1,
                    "type": "math_graph",
                    "title": title,
                    "data": {"title": title, "expressions": exprs, "x_min": x_min, "x_max": x_max, "samples": 360, "discrete": discrete, "x_label": "n" if discrete else "x", "y_label": y_lbl},
                },
                "response_mode": ResponseMode.CHART_EXPLANATION,
            }

    # 3. Educational SVG Diagrams
    diag_map: list[tuple[tuple[str, ...], str, dict[str, Any]]] = [
        (("binary search tree", "bst "), "bst", {"title": "Binary Search Tree (BST)", "values": [50, 30, 70, 20, 40, 60, 80]}),
        (("avl tree",), "avl_tree", {"title": "Balanced AVL Tree", "values": [30, 20, 40, 10, 25, 35, 50]}),
        (("binary tree",), "binary_tree", {"title": "Binary Tree Structure", "values": [1, 2, 3, 4, 5, 6, 7]}),
        (("doubly linked list",), "doubly_linked_list", {"title": "Doubly Linked List", "items": ["10", "24", "37", "55"]}),
        (("linked list",), "linked_list", {"title": "Singly Linked List", "items": ["Head: 12", "25", "48", "NULL"]}),
        (("hash table",), "hash_table", {"title": "Hash Table Buckets", "items": ["k1→B0", "k2→B2", "k3→B2 (chaining)", "k4→B4"]}),
        (("memory hierarchy",), "memory_hierarchy", {"title": "Computer Memory Hierarchy", "levels": [
            {"label": "Registers", "detail": "~1 KB • < 1 ns"},
            {"label": "L1 / L2 / L3 Cache", "detail": "64 KB – 16 MB • 1–12 ns"},
            {"label": "Main RAM (DDR5)", "detail": "16 GB • ~60 ns"},
            {"label": "NVMe SSD Storage", "detail": "512 GB • ~50 µs"},
        ]}),
        (("cache mapping",), "cache_mapping", {"title": "Direct & Set-Associative Cache Mapping"}),
        (("cpu pipeline", "instruction pipeline", "pipeline"), "pipeline", {"title": "5-Stage CPU Instruction Pipeline", "items": ["IF (Fetch)", "ID (Decode)", "EX (Execute)", "MEM (Memory)", "WB (Writeback)"]}),
        (("cpu block", "data path", "datapath"), "cpu_datapath", {"title": "CPU Datapath & Control Unit"}),
        (("stack",), "stack", {"title": "Stack (LIFO)", "items": ["10", "20", "30 (Top)"]}),
        (("queue",), "queue", {"title": "Queue (FIFO)", "items": ["Front: A", "B", "C", "Rear: D"]}),
        (("heap",), "heap", {"title": "Max-Heap Structure", "values": [95, 78, 82, 40, 61, 55, 70]}),
        (("time-shifting", "convolution"), "convolution", {"title": "Signal Transformation & Convolution Flow", "items": ["x[n]", "Flip h[-k]", "Shift h[n-k]", "Multiply", "Sum y[n]"]}),
    ]
    if any(w in low for w in ("diagram", "illustrate", "figure", "teach me", "explain", "show ", "draw ", "visuali", "structure of")):
        for keys, kind, extra_data in diag_map:
            if any(k in eff_low for k in keys):
                return {
                    "component": {"version": 1, "type": "educational_diagram", "title": extra_data["title"], "data": {"kind": kind, **extra_data}},
                    "response_mode": ResponseMode.DIAGRAM_EXPLANATION,
                }

    # 4. Algorithm Flowcharts / Decision Trees
    if "flowchart" in eff_low or "decision tree" in eff_low:
        return {
            "component": {
                "version": 1,
                "type": "flowchart",
                "title": "Algorithm Flowchart" if "sort" in eff_low or "search" in eff_low else "Process Flowchart",
                "data": {"auto_from_topic": (resolved_topic or cmd)[:120]},
            },
            "response_mode": ResponseMode.DIAGRAM_EXPLANATION,
        }

    # 5. Explicit Numeric Data Charts
    if any(k in low for k in ("bar chart", "pie chart", "donut chart", "line chart", "scatter plot", "histogram")) and re.search(r"\d", cmd):
        ctype = "bar_chart"
        if "donut" in low:
            ctype = "donut_chart"
        elif "pie" in low:
            ctype = "pie_chart"
        elif "line" in low:
            ctype = "line_chart"
        elif "scatter" in low:
            ctype = "scatter_plot"
        elif "histogram" in low:
            ctype = "histogram"
        # Extract label:number pairs if given directly in prompt
        pairs = re.findall(r"([A-Za-z][A-Za-z0-9 _\-]{0,22}?)\s*[:=]\s*(-?\d+(?:\.\d+)?)", cmd)
        if pairs:
            return {
                "component": {
                    "version": 1,
                    "type": ctype,
                    "title": "Data Visualization",
                    "data": {
                        "title": "Prompt Data Chart",
                        "labels": [p[0].strip() for p in pairs],
                        "series": [{"name": "Values", "values": [float(p[1]) for p in pairs]}],
                        "source_note": "Exact values extracted from user prompt",
                    },
                },
                "response_mode": ResponseMode.CHART_EXPLANATION,
            }

    return None


# ── Unified Authoritative TaskContract Builder ────────────────────────────────

def build_task_contract(
    command: str,
    context_text: str = "",
    attachments: list[dict[str, Any]] | None = None,
    inference_manager: Any = None,
) -> TaskContract:
    """
    Build the authoritative TaskContract before tool selection or execution.
    Uses fast deterministic routing + entity extraction first (0 LLM overhead for clear requests),
    falling back to compact structured JSON classification only when truly ambiguous.
    """
    raw = (command or "").strip()
    cmd = normalize_informal_command(raw)
    cmd_l = cmd.lower()
    has_att = bool(attachments)
    entities = extract_named_entities(raw)
    decision = classify_intent(raw, has_attachments=has_att)
    resolved_topic = resolve_contextual_topic(raw, context_text)
    deliverables, code_requested, clean_topic, code_only_visual = classify_deliverables(raw, resolved_topic, attachments=attachments)

    # 1. Deterministic Time / Math / SysInfo / App Open
    if decision.kind == "deterministic_time":
        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.INFORMATION_RETRIEVAL,
            response_mode=ResponseMode.SHORT_ANSWER,
            objective="Return current local date/time",
            entities=entities,
            required_outcomes=[OutcomeRequirement("time_read", "Return current system time/date")],
            fast_path={"kind": "deterministic_time", **decision.payload},
        )
    if decision.kind == "deterministic_math":
        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.MATHEMATICAL_COMPUTATION,
            response_mode=ResponseMode.MATH_SOLUTION,
            objective=f"Compute expression: {decision.payload.get('expression')}",
            entities=entities,
            required_outcomes=[OutcomeRequirement("math_eval", "Evaluate arithmetic accurately")],
            fast_path={"kind": "deterministic_math", **decision.payload},
        )
    if decision.kind == "deterministic_sysinfo":
        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.INFORMATION_RETRIEVAL,
            response_mode=ResponseMode.SHORT_ANSWER,
            objective="Inspect local system and hardware telemetry",
            allowed_tools=["system_info"],
            forbidden_tools=["content_generator", "office_suite"],
            required_outcomes=[OutcomeRequirement("sysinfo", "Read local system info")],
            fast_path={"kind": "deterministic_sysinfo", **decision.payload},
        )
    if decision.kind == "deterministic_app":
        app_name = decision.payload["app_name"]
        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DESKTOP_OPERATION,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=f"Open application: {app_name}",
            application=app_name,
            entities=entities,
            constraints={"use_requested_application": True},
            allowed_tools=["desktop_automation"],
            forbidden_tools=["content_generator", "office_suite", "code_runner"],
            required_outcomes=[OutcomeRequirement("app_open", f"Application '{app_name}' opened & verified")],
            plan_steps=[
                PlanStepContract(1, f"Launch or focus {app_name}", tool="desktop_automation", purpose="Open target application", expected_result=f"{app_name} window or process active", required_params=["action", "app_name"]),
            ],
            fast_path={"kind": "deterministic_app", **decision.payload},
        )

    # 2. Media Playback & Combined Browser-Media Operations (ZERO drift into content_generator!)
    is_media_action = bool(
        re.search(r"\b(?:play|watch|stream|pause|resume|mute|unmute|search)\b", cmd_l)
        and (
            any(w in cmd_l for w in ("youtube", "youtu.be", "spotify", "video", "music", "song", "podcast", "channel", "track"))
        )
    )
    if is_media_action and not any(w in cmd_l for w in ("word", ".docx", ".pdf", "spreadsheet", "powerpoint")):
        app = next((e.raw_text for e in entities if e.entity_type == "application"), "")
        svc = next((e.raw_text for e in entities if e.entity_type == "service"), "YouTube" if "youtube" in cmd_l else "")
        channel_ent = next((e for e in entities if e.entity_type == "youtube_channel"), None)
        title_ent = next((e for e in entities if e.entity_type == "media_title"), None)
        action_verb = "pause" if re.search(r"\bpause\b", cmd_l) else ("resume" if re.search(r"\bresume\b", cmd_l) else ("search" if re.search(r"\bsearch\b", cmd_l) and not re.search(r"\bplay\b", cmd_l) else "play"))
        target_label = (channel_ent.raw_text if channel_ent else (title_ent.raw_text if title_ent else ""))

        outcomes: list[OutcomeRequirement] = []
        plan: list[PlanStepContract] = []
        step_i = 1
        if app:
            outcomes.append(OutcomeRequirement("app_open", f"{app} opened"))
            plan.append(PlanStepContract(step_i, f"Launch or activate {app}", tool="desktop_automation", purpose="Open user-requested browser", expected_result=f"{app} window active"))
            step_i += 1
        if svc:
            outcomes.append(OutcomeRequirement("site_loaded", f"{svc} loaded"))
            plan.append(PlanStepContract(step_i, f"Navigate to {svc}", tool="browser_control", purpose="Load target service", expected_result=f"{svc} page loaded"))
            step_i += 1
        if channel_ent:
            outcomes.append(OutcomeRequirement("channel_identified", f"Requested channel '{channel_ent.raw_text}' identified"))
            plan.append(PlanStepContract(step_i, f"Search exact channel name '{channel_ent.raw_text}'", tool="browser_control", purpose="Preserve exact entity during search", expected_result="Matching channel found"))
            step_i += 1
            outcomes.append(OutcomeRequirement("video_belongs_to_channel", f"Selected video belongs to '{channel_ent.raw_text}'"))
            plan.append(PlanStepContract(step_i, f"Select a video from channel '{channel_ent.raw_text}'", tool="browser_control", purpose="Ensure channel ownership matches entity", expected_result="Video page on matching channel"))
            step_i += 1
        if action_verb == "play":
            outcomes.append(OutcomeRequirement("media_playing", "Active video playback started & verified"))
            plan.append(PlanStepContract(step_i, "Start and verify active media playback", tool="browser_control", purpose="Verify HTML5 player unpaused & advancing", expected_result="currentTime advancing"))
        elif action_verb == "pause":
            outcomes.append(OutcomeRequirement("media_paused", "Media playback paused"))
            plan.append(PlanStepContract(step_i, "Pause active media playback", tool="browser_control", purpose="Pause active media element", expected_result="player paused"))

        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.MEDIA_PLAYBACK if action_verb in ("play", "pause", "resume") else IntentCategory.BROWSER_OPERATION,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=(
                f"{action_verb.title()} a video from requested channel '{target_label}' on {svc or 'browser'}"
                if channel_ent else f"{action_verb.title()} requested media '{target_label or svc}' using {app or 'browser'}"
            ),
            application=app,
            service=svc,
            entities=entities,
            constraints={"use_requested_application": bool(app), "preserve_exact_entities": True, "action": action_verb, "target": target_label},
            allowed_tools=["desktop_automation", "browser_control"],
            forbidden_tools=["content_generator", "office_suite", "code_runner", "file_manager"],
            required_outcomes=outcomes,
            plan_steps=plan,
            fast_path={"kind": "direct_media", "action": action_verb, "app": app, "service": svc, "channel": channel_ent.raw_text if channel_ent else "", "query": target_label},
        )

    # 3. Document Creation & Modification (Direct pipeline or multi-step office)
    doc_spec = detect_document_request(raw, has_attachments=has_att)
    if doc_spec is not None:
        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DOCUMENT_MODIFICATION if doc_spec.edit_active_word else IntentCategory.DOCUMENT_CREATION,
            response_mode=ResponseMode.ARTIFACT_RESULT,
            objective=f"{'Edit active Word document' if doc_spec.edit_active_word else 'Create and verify'} {doc_spec.doc_type.upper()} document on '{doc_spec.topic}'",
            application="Microsoft Word" if doc_spec.doc_type == "docx" and doc_spec.open_app else "",
            entities=entities,
            allowed_tools=["content_generator", "office_suite", "desktop_automation"],
            forbidden_tools=["browser_control", "code_runner"],
            required_outcomes=[
                OutcomeRequirement("content_generated", "Structured content generated and validated"),
                OutcomeRequirement("file_verified", f"Verified {doc_spec.doc_type.upper()} output on disk"),
            ],
            fast_path={"kind": "direct_document", "spec": doc_spec},
        )

    # 4. Explicit or Contextual Visualization / Interactive Widget / Diagram / Flowchart Deliverables
    has_visual_deliverable = any(d.required and d.type in VISUAL_DELIVERABLE_TYPES for d in deliverables)
    canvas_req = None if code_only_visual else detect_canvas_request(raw, resolved_topic, attachments=attachments)
    is_desktop_doc_or_file = (
        any(w in cmd_l for w in ("word", ".docx", ".pptx", ".pdf", "save file", "organize"))
        or any(w in cmd_l for w in ("create excel", "create spreadsheet", "new spreadsheet", "write to excel"))
        or (".xlsx" in cmd_l and not canvas_req)
    )
    if (canvas_req or has_visual_deliverable) and not code_only_visual and not is_desktop_doc_or_file:
        comp = (canvas_req or {}).get("component") or (((canvas_req or {}).get("components") or [{}])[0])
        comp_type = comp.get("type", "")
        is_interactive = "interactive" in comp_type or any(d.type == DeliverableType.INTERACTIVE_WIDGET for d in deliverables)
        if canvas_req and "response_mode" in canvas_req:
            rmode = canvas_req["response_mode"]
        elif is_interactive:
            rmode = ResponseMode.INTERACTIVE_EXPLANATION
        elif any(d.type in (DeliverableType.FLOWCHART, DeliverableType.DIAGRAM) for d in deliverables):
            rmode = ResponseMode.DIAGRAM_EXPLANATION
        elif any(d.type == DeliverableType.MARKDOWN and d.required for d in deliverables) or len(deliverables) > 1:
            rmode = ResponseMode.MIXED_RICH
        else:
            rmode = ResponseMode.CHART_EXPLANATION

        req_outcomes = [
            OutcomeRequirement("visual_rendered", f"Validated {comp.get('title') or comp_type or 'visualization'} rendered in ARIA Canvas"),
        ]
        if code_requested:
            req_outcomes.append(OutcomeRequirement("source_code_included", "Explicitly requested source code included cleanly"))
        if any(d.type == DeliverableType.MARKDOWN and d.required for d in deliverables):
            req_outcomes.append(OutcomeRequirement("explanation_delivered", "Structured Markdown explanation delivered"))

        allowed = ["visualizer"] + (["code_runner"] if code_requested else [])
        forbidden = ["office_suite", "desktop_automation", "content_generator"] + ([] if code_requested else ["code_runner"])
        subj = comp.get("title") or clean_topic or raw[:90]
        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.INTERACTIVE_EXPLANATION if is_interactive else IntentCategory.VISUALIZATION,
            response_mode=rmode,
            objective=f"Explain and render visual deliverable for '{subj}'" if any(d.type == DeliverableType.MARKDOWN and d.required for d in deliverables) else f"Render validated visual deliverable for '{subj}'",
            topic=clean_topic,
            entities=entities,
            deliverables=deliverables,
            code_requested=code_requested,
            resolved_context_topic=resolved_topic,
            constraints={
                "code_requested": code_requested,
                "suppress_unsolicited_plotting_code": not code_requested,
                "preserve_context_topic": bool(resolved_topic),
            },
            allowed_tools=allowed,
            forbidden_tools=forbidden,
            required_outcomes=req_outcomes,
            canvas_hint=canvas_req or {},
        )

    # 5. Pure Knowledge Explanation / Comparison / Tutorial / Pure Write-Code (Direct Streaming Chat)
    if decision.kind == "chat" or (code_only_visual and not _EXPLICIT_CODE_EXEC_RE.search(cmd)):
        rmode = ResponseMode.DETAILED_EXPLANATION
        intent_cat = IntentCategory.KNOWLEDGE_EXPLANATION
        if code_only_visual or code_requested or any(w in cmd_l for w in ("write a python", "write a c", "write a java", "algorithm", "function in", "code example", "python code")):
            rmode = ResponseMode.PROGRAMMING
            intent_cat = IntentCategory.CODE_GENERATION
        elif any(w in cmd_l for w in ("compare", "versus", " vs ", "difference between")):
            rmode = ResponseMode.COMPARISON
        elif any(w in cmd_l for w in ("teach me", "step-by-step", "step by step", "from zero", "tutorial")):
            rmode = ResponseMode.TUTORIAL
        elif any(w in cmd_l for w in ("solve ", "integral", "derivative", "equation", "formula")):
            rmode = ResponseMode.MATH_SOLUTION
        elif len(cmd.split()) <= 5 and any(g in cmd_l for g in ("hi", "hello", "hey", "thanks", "who are you")):
            rmode = ResponseMode.SHORT_ANSWER
            intent_cat = IntentCategory.GENERAL_CONVERSATION

        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=intent_cat,
            response_mode=rmode,
            objective=f"Answer and explain concisely & clearly: {raw[:100]}",
            topic=clean_topic,
            entities=entities,
            deliverables=deliverables,
            code_requested=code_requested,
            resolved_context_topic=resolved_topic,
            allowed_tools=[],
            required_outcomes=[OutcomeRequirement("answer_streamed", "Relevant formatted answer delivered")],
        )

    # 6. Code Execution & Compilation Tasks
    if _EXPLICIT_CODE_EXEC_RE.search(cmd) and not any(w in cmd_l for w in ("word", ".docx", ".pptx", ".xlsx")):
        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DEBUGGING if "debug" in cmd_l or "fix " in cmd_l else IntentCategory.CODE_EXECUTION,
            response_mode=ResponseMode.PROGRAMMING,
            objective=f"Write, compile/execute, and verify code with tests: {raw[:100]}",
            entities=entities,
            allowed_tools=["code_runner", "file_manager"],
            forbidden_tools=["browser_control", "content_generator", "office_suite"],
            required_outcomes=[
                OutcomeRequirement("code_ran", "Code compiled/executed via code_runner"),
                OutcomeRequirement("tests_passed", "Tests verified without errors"),
            ],
        )

    # 7. File Management Tasks
    if any(w in cmd_l for w in ("organize", "duplicate", "zip ", "unzip ", "rename file", "downloads folder")) and not any(w in cmd_l for w in ("search web", "youtube", "chrome")):
        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.FILE_MANAGEMENT,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=f"Safely inspect/organize files as requested: {raw[:100]}",
            entities=entities,
            allowed_tools=["file_manager"],
            forbidden_tools=["browser_control", "content_generator"],
            required_outcomes=[OutcomeRequirement("file_op", "File operation completed safely with approval where required")],
        )

    # 8. Browser Navigation / Web Research
    if any(w in cmd_l for w in ("open chrome", "open edge", "chrome", "browser", "website", "url", ".com", ".org", "search the web", "research online")):
        app = next((e.raw_text for e in entities if e.entity_type == "application"), "")
        svc = next((e.raw_text for e in entities if e.entity_type == "service"), "")
        is_research = any(w in cmd_l for w in ("research", "find out", "look up", "summarize", "latest"))
        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.WEB_RESEARCH if is_research else IntentCategory.BROWSER_OPERATION,
            response_mode=ResponseMode.RESEARCH_REPORT if is_research else ResponseMode.ACTION_RESULT,
            objective=f"Execute browser operation / research: {raw[:110]}",
            application=app,
            service=svc,
            entities=entities,
            allowed_tools=["desktop_automation", "browser_control"] + (["content_generator", "office_suite"] if is_research and any(w in cmd_l for w in ("report", "save", "word", "pdf")) else []),
            forbidden_tools=[] if is_research else ["content_generator", "office_suite", "code_runner"],
            required_outcomes=[
                *([] if not app else [OutcomeRequirement("app_open", f"{app} opened")]),
                OutcomeRequirement("browser_verified", "Target page loaded or research retrieved"),
            ],
        )

    # 9. PowerPoint / Excel / Combined Workflow (including compact LLM contract fallback when unknown)
    if any(w in cmd_l for w in ("powerpoint", "presentation", ".pptx", "slides", "excel", "spreadsheet", ".xlsx", "expense tracker", "word", ".docx", ".pdf")):
        return TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DOCUMENT_CREATION if not has_att else IntentCategory.COMBINED_WORKFLOW,
            response_mode=ResponseMode.ARTIFACT_RESULT,
            objective=f"Create and verify requested deliverable: {raw[:110]}",
            entities=entities,
            allowed_tools=["content_generator", "office_suite", "file_manager", "desktop_automation"],
            forbidden_tools=["code_runner"],
            required_outcomes=[OutcomeRequirement("file_verified", "Requested deliverable saved & verified on disk")],
        )

    # 10. General Combined Workflow (optionally refined cleanly via compact JSON if inference is passed & offline available)
    contract = TaskContract(
        raw_command=raw,
        normalized_command=cmd,
        intent=IntentCategory.COMBINED_WORKFLOW,
        response_mode=ResponseMode.MIXED_RICH if canvas_req else ResponseMode.ACTION_RESULT,
        objective=raw[:160],
        topic=clean_topic,
        entities=entities,
        deliverables=deliverables,
        code_requested=code_requested,
        resolved_context_topic=resolved_topic,
        allowed_tools=["visualizer", "file_manager", "office_suite", "content_generator", "code_runner", "browser_control", "desktop_automation", "system_info"],
        required_outcomes=[OutcomeRequirement("objective_done", f"Accomplish: {raw[:90]}")],
    )
    if inference_manager is not None:
        try:
            prompt = (
                f"Classify user command into ONE intent and concise objective without renaming entities.\n"
                f"Command: {raw}\n"
                f"Extracted exact entities: {[e.raw_text for e in entities]}\n"
                'JSON schema: {"intent":"general_conversation|knowledge_explanation|web_research|desktop_operation|browser_operation|media_playback|file_management|document_creation|code_execution|visualization|combined_workflow","objective":"...","allowed_tools":["tool1"]}'
            )
            jr = inference_manager.generate_json(prompt=prompt, system_prompt="Classify user intent accurately. Never rewrite proper nouns.", max_tokens=180)
            if jr.success and jr.text:
                parsed = json.loads(jr.text)
                if isinstance(parsed, dict) and parsed.get("objective"):
                    contract.objective = str(parsed["objective"])[:180]
                    if parsed.get("intent"):
                        contract.intent = str(parsed["intent"])
        except Exception:
            pass
    return contract

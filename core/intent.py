"""
ARIA — Intent Recognition, Typo Normalization, Ambiguity Detection & Fast-Path Router (v5.1)
Handles trivial deterministic tasks directly without invoking expensive LLM inference,
detects single-shot document workflows, and identifies material domain ambiguity
against conversation/attachment/memory context before generating off-target content.
"""

from __future__ import annotations

import ast
import datetime
import operator
import re
from dataclasses import dataclass
from typing import Any, Optional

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
    r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?([a-zA-Z0-9 ._\-]+?)(?:\s+app|\s+application)?[.!?]*$",
    re.IGNORECASE,
)

_KNOWN_SIMPLE_APPS = {
    "calculator", "calc", "notepad", "paint", "mspaint",
    "file explorer", "explorer", "task manager", "terminal", "windows terminal",
    "chrome", "google chrome", "edge", "microsoft edge", "firefox",
    "word", "microsoft word", "excel", "microsoft excel",
    "powerpoint", "microsoft powerpoint", "vs code", "vscode", "code",
}

_TIME_RE = re.compile(
    r"^(?:what(?:'s|\s+is)\s+the\s+(?:current\s+)?(?:time(?:\s+and\s+date)?|date(?:\s+and\s+time)?)|"
    r"what\s+time\s+is\s+it|current\s+(?:time(?:\s+and\s+date)?|date(?:\s+and\s+time)?)|"
    r"(?:today'?s?\s+date|date\s+today)|"
    r"tell\s+me\s+the\s+(?:time(?:\s+and\s+date)?|date)|time\s+please)[?!.]*$",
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

    # 5. Pure Conversational Q&A vs Agentic Execution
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

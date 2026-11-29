"""
ARIA — Intent Recognition & Deterministic Fast-Path Router (v5.0)
Handles trivial deterministic tasks directly without invoking expensive LLM inference,
and cleanly separates pure Q&A from autonomous multi-step execution.
"""

from __future__ import annotations

import ast
import datetime
import operator
import re
from dataclasses import dataclass
from typing import Any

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


@dataclass
class IntentDecision:
    kind: str  # "deterministic_math" | "deterministic_time" | "deterministic_app" | "deterministic_sysinfo" | "chat" | "agentic"
    payload: dict[str, Any]


_ACTION_VERBS_RE = re.compile(
    r"\b("
    r"open|launch|start|close|kill|focus|arrange|minimize|maximize|"
    r"create|make|generate|prepare|build|compile|execute|run|test|debug|"
    r"save|write\s+to|save\s+as|export|"
    r"organize|sort|clean\s+up|move|copy|rename|delete|remove|extract|archive|zip|unzip|duplicate|"
    r"search\s+(?:the\s+)?(?:web|online|internet|downloads|documents|files|for)|research|compare|browse|navigate|download|fill|click|type|"
    r"send|message|whatsapp|"
    r"word|docx|excel|xlsx|spreadsheet|powerpoint|pptx|slides|presentation|pdf|"
    r"c\s+program|python\s+script|folder|directory|file|screenshot|screen"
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
    r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?([a-zA-Z0-9 ._\-]+?)(?:\s+app|\s+application)?[.!?]?$",
    re.IGNORECASE,
)

_KNOWN_SIMPLE_APPS = {
    "calculator", "calc", "notepad", "paint", "mspaint",
    "file explorer", "explorer", "task manager", "terminal", "windows terminal",
    "chrome", "edge", "firefox", "word", "excel", "powerpoint", "vs code", "vscode",
}

_TIME_RE = re.compile(
    r"^(?:what(?:'s|\s+is)\s+the\s+(?:current\s+)?(?:time(?:\s+and\s+date)?|date(?:\s+and\s+time)?)|current\s+(?:time(?:\s+and\s+date)?|date(?:\s+and\s+time)?)|today'?s?\s+date|tell\s+me\s+the\s+(?:time(?:\s+and\s+date)?|date))[?!.]*$",
    re.IGNORECASE,
)

_SYSINFO_RE = re.compile(
    r"^(?:check\s+)?(?:system\s+(?:status|info|health|diagnostics)|hardware\s+(?:info|stats|specs)|vram\s+usage|ram\s+usage|cpu\s+usage)[?!.]*$",
    re.IGNORECASE,
)


def classify_intent(command: str, has_attachments: bool = False) -> IntentDecision:
    """Classify user input deterministically before deciding whether AI planning is needed."""
    cmd = (command or "").strip()

    # 1. Deterministic Time / Date (zero AI)
    if _TIME_RE.match(cmd):
        now = datetime.datetime.now()
        return IntentDecision(
            kind="deterministic_time",
            payload={"answer": now.strftime("It is %I:%M %p on %A, %B %d, %Y.")},
        )

    # 2. Deterministic Arithmetic (zero AI)
    math_candidate = re.sub(r"^(?:calculate|compute|eval(?:uate)?|what\s+is)\s+", "", cmd, flags=re.IGNORECASE).rstrip("?=. ")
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
    m_app = _SIMPLE_APP_OPEN_RE.match(cmd)
    if m_app and not has_attachments:
        app_candidate = m_app.group(1).strip().lower()
        if app_candidate in _KNOWN_SIMPLE_APPS:
            return IntentDecision(kind="deterministic_app", payload={"app_name": app_candidate})

    # 5. Pure Conversational Q&A vs Agentic Execution
    if not has_attachments and not _ACTION_VERBS_RE.search(cmd):
        if _CHAT_PREFIX_RE.search(cmd) or len(cmd.split()) <= 10:
            return IntentDecision(kind="chat", payload={})

    return IntentDecision(kind="agentic", payload={})

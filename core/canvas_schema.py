"""
ARIA Canvas — Safe Mathematical Evaluator, Component Registry & Validator (v6.0)
Provides:
  - AST-verified SafeMathEvaluator (sin, cos, tan, exp, log, sqrt, normal PDF, etc.)
    for deterministic graph point sampling (never eval(), never hallucinated coordinates)
  - Strictly allowlisted & bounded schema validator for version=1 visual components:
    markdown, math_formula, code_block, data_table, task_result, artifact_card,
    line_chart, bar_chart, pie_chart, scatter_plot, histogram, math_graph,
    educational_diagram, flowchart, interactive_calculator, interactive_demo
  - XSS / dangerous URI / oversized payload sanitization across all component fields
  - Mermaid flowchart/sequence parser producing bounded trusted DAG/sequence specs
"""

from __future__ import annotations

import ast
import math
import operator
import re
from typing import Any

COMPONENT_SCHEMA_VERSION = 1

ALLOWED_COMPONENT_TYPES = {
    "markdown",
    "math_formula",
    "code_block",
    "data_table",
    "task_result",
    "artifact_card",
    "line_chart",
    "bar_chart",
    "pie_chart",
    "scatter_plot",
    "histogram",
    "math_graph",
    "educational_diagram",
    "flowchart",
    "interactive_calculator",
    "interactive_demo",
}

ALLOWED_DIAGRAM_KINDS = {
    "array", "stack", "queue", "linked_list", "doubly_linked_list",
    "binary_tree", "bst", "avl_tree", "heap", "graph", "hash_table",
    "memory_hierarchy", "cache_mapping", "cpu_datapath", "pipeline", "registers",
    "continuous_signal", "discrete_signal", "block_diagram", "time_shift", "convolution",
    "process", "timeline", "layers", "comparison",
}

ALLOWED_WIDGET_TEMPLATES = {
    "compound_interest",
    "percentage_calculator",
    "unit_converter",
    "arithmetic_calculator",
    "statistics_calculator",
    "probability_calculator",
    "fourier_explorer",
    "wave_explorer",
    "exponential_explorer",
    "normal_explorer",
    "binary_search_demo",
    "sorting_demo",
    "stack_queue_demo",
    "tree_traversal_demo",
}

MAX_CHART_POINTS = 1000
MAX_CHART_SERIES = 8
MAX_DIAGRAM_NODES = 40
MAX_DIAGRAM_EDGES = 80
MAX_TEXT_LEN = 12000

_UNSAFE_HTML_RE = re.compile(
    r"<\s*(?:script|iframe|object|embed|svg|style|link|meta|form)\b|on[a-z]+\s*=|javascript:|vbscript:",
    re.IGNORECASE,
)


def sanitize_plain_text(val: Any, max_len: int = 400) -> str:
    """Strip unsafe executable HTML/URI fragments while preserving readable text."""
    s = str(val if val is not None else "")
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s)
    s = _UNSAFE_HTML_RE.sub("", s)
    return s[:max_len]


# ── Deterministic AST Math Expression Evaluator (Zero eval()) ─────────────────

def _normpdf(x: float, mu: float = 0.0, sigma: float = 1.0) -> float:
    if sigma <= 0:
        raise ValueError("sigma must be positive")
    z = (x - mu) / sigma
    return math.exp(-0.5 * z * z) / (sigma * math.sqrt(2.0 * math.pi))


_SAFE_FUNCS: dict[str, Any] = {
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "sinh": math.sinh,
    "cosh": math.cosh,
    "tanh": math.tanh,
    "exp": math.exp,
    "log": math.log,
    "ln": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "sqrt": math.sqrt,
    "abs": abs,
    "floor": math.floor,
    "ceil": math.ceil,
    "max": max,
    "min": min,
    "pow": pow,
    "normpdf": _normpdf,
    "sinc": lambda x: 1.0 if abs(x) < 1e-12 else math.sin(math.pi * x) / (math.pi * x),
    "step": lambda x: 1.0 if x >= 0 else 0.0,
    "rect": lambda x: 1.0 if abs(x) <= 0.5 else 0.0,
    "sign": lambda x: 1.0 if x > 0 else (-1.0 if x < 0 else 0.0),
    "square": lambda x: 1.0 if math.sin(x) >= 0 else -1.0,
    "sawtooth": lambda x: ((x / math.pi + 1.0) % 2.0) - 1.0,
    "triangle": lambda x: (2.0 / math.pi) * math.asin(math.sin(x)),
}

_SAFE_CONSTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
}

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


def _preprocess_math_expr(expr: str) -> str:
    s = (expr or "").strip()
    s = s.replace("^", "**").replace("×", "*").replace("÷", "/").replace("−", "-")
    # Handle implicit multiplication conservatively: "2x" -> "2*x", "2pi" -> "2*pi", ")(" -> ")*("
    s = re.sub(r"(\d)\s*(?=[a-zA-Z\(])", r"\1*", s)
    s = re.sub(r"\)\s*(?=[0-9a-zA-Z\(])", r")*", s)
    return s


class SafeMathExpression:
    """Compiled AST math expression safe for repeated deterministic sampling."""

    def __init__(self, expr: str) -> None:
        raw = (expr or "").strip()
        if not raw or len(raw) > 160:
            raise ValueError("Expression must be 1..160 characters")
        cleaned = _preprocess_math_expr(raw)
        self.expr = raw
        self._tree = ast.parse(cleaned, mode="eval")
        self._validate_node(self._tree, depth=0)

    def _validate_node(self, node: ast.AST, depth: int) -> None:
        if depth > 24:
            raise ValueError("Expression nesting exceeds limit")
        if isinstance(node, ast.Expression):
            self._validate_node(node.body, depth + 1)
        elif isinstance(node, ast.Constant):
            if not isinstance(node.value, (int, float)) or isinstance(node.value, bool):
                raise ValueError("Only numeric constants allowed")
        elif isinstance(node, ast.Name):
            if node.id not in ("x", "t", "n", *_SAFE_FUNCS.keys(), *_SAFE_CONSTS.keys()):
                raise ValueError(f"Unknown symbol '{node.id}'")
        elif isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            self._validate_node(node.operand, depth + 1)
        elif isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            self._validate_node(node.left, depth + 1)
            self._validate_node(node.right, depth + 1)
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_FUNCS or node.keywords:
                raise ValueError("Unsupported function call")
            if len(node.args) > 4:
                raise ValueError("Too many function arguments")
            for arg in node.args:
                self._validate_node(arg, depth + 1)
        else:
            raise ValueError(f"Disallowed AST construct: {type(node).__name__}")

    def eval_at(self, var_val: float) -> float | None:
        def _run(node: ast.AST) -> float:
            if isinstance(node, ast.Expression):
                return _run(node.body)
            if isinstance(node, ast.Constant):
                return float(node.value)
            if isinstance(node, ast.Name):
                if node.id in ("x", "t", "n"):
                    return float(var_val)
                if node.id in _SAFE_CONSTS:
                    return _SAFE_CONSTS[node.id]
                raise ValueError(node.id)
            if isinstance(node, ast.UnaryOp):
                return float(_UNARY_OPS[type(node.op)](_run(node.operand)))
            if isinstance(node, ast.BinOp):
                left = _run(node.left)
                right = _run(node.right)
                if isinstance(node.op, ast.Pow) and abs(right) > 500:
                    raise ValueError("Exponent out of bounds")
                return float(_BIN_OPS[type(node.op)](left, right))
            if isinstance(node, ast.Call):
                fn = _SAFE_FUNCS[node.func.id]  # type: ignore[attr-defined]
                args = [_run(a) for a in node.args]
                return float(fn(*args))
            raise ValueError("Invalid AST")

        try:
            v = _run(self._tree)
            if math.isnan(v) or math.isinf(v) or abs(v) > 1e6:
                return None
            return round(v, 6)
        except Exception:
            return None


def sample_math_graph(
    expressions: list[dict[str, Any]],
    x_min: float = -6.283185,
    x_max: float = 6.283185,
    samples: int = 360,
    discrete: bool = False,
) -> dict[str, Any]:
    """Deterministically calculate plot series points from safe expressions."""
    if x_max <= x_min:
        raise ValueError("x_max must be greater than x_min")
    n_pts = max(8, min(int(samples), MAX_CHART_POINTS))
    compiled_series: list[dict[str, Any]] = []

    if discrete:
        start_i = int(math.ceil(x_min))
        end_i = int(math.floor(x_max))
        if end_i - start_i > MAX_CHART_POINTS:
            end_i = start_i + MAX_CHART_POINTS
        xs = [float(i) for i in range(start_i, end_i + 1)] or [float(x_min), float(x_max)]
    else:
        step = (x_max - x_min) / (n_pts - 1)
        xs = [round(x_min + i * step, 6) for i in range(n_pts)]

    for item in expressions[:MAX_CHART_SERIES]:
        expr_str = str(item.get("expr") or "").strip()
        label = sanitize_plain_text(item.get("label") or expr_str, 80)
        compiled = SafeMathExpression(expr_str)
        points = []
        for x in xs:
            y = compiled.eval_at(x)
            points.append({"x": x, "y": y})
        compiled_series.append({
            "label": label,
            "expr": expr_str,
            "points": points,
        })

    return {
        "x_min": x_min,
        "x_max": x_max,
        "discrete": discrete,
        "samples": len(xs),
        "series": compiled_series,
    }


def compute_fourier_series(
    waveform: str = "square",
    harmonics: int = 7,
    frequency: float = 1.0,
    amplitude: float = 1.0,
    x_min: float = -6.283185,
    x_max: float = 6.283185,
    samples: int = 440,
) -> dict[str, Any]:
    """
    Deterministically compute periodic target signal, fundamental mode, and multiple
    partial Fourier sums S_N(x) showing progressive convergence and Gibbs phenomenon.
    """
    wf = (waveform or "square").strip().lower()
    n_max = max(1, min(15, int(harmonics)))
    w = max(0.1, min(10.0, float(frequency)))
    amp = max(0.1, min(10.0, float(amplitude)))
    n_pts = max(80, min(int(samples), MAX_CHART_POINTS))
    step = (x_max - x_min) / (n_pts - 1)
    xs = [round(x_min + i * step, 6) for i in range(n_pts)]

    # Target periodic function with explicit None discontinuity breaks for clean visual rendering
    target_pts: list[dict[str, float | None]] = []
    prev_val: float | None = None
    for x in xs:
        u = w * x
        if wf == "sawtooth":
            val = amp * (((u / math.pi + 1.0) % 2.0) - 1.0)
        elif wf == "triangle":
            val = amp * (2.0 / math.pi) * math.asin(math.sin(u))
        elif wf == "pulse":
            val = amp if math.sin(u) >= 0.4 else 0.0
        else:  # square
            s = math.sin(u)
            val = amp if s >= 0 else -amp
        if prev_val is not None and abs(val - prev_val) > amp * 0.9:
            target_pts.append({"x": x, "y": None})
        target_pts.append({"x": x, "y": round(val, 6)})
        prev_val = val

    def _fourier_at(x: float, n_terms: int) -> float:
        u = w * x
        total = 0.0
        if wf == "sawtooth":
            for k in range(1, n_terms + 1):
                sign_k = -1.0 if (k % 2 == 0) else 1.0
                total += sign_k * math.sin(k * u) / k
            return amp * (2.0 / math.pi) * total
        if wf == "triangle":
            for idx in range(n_terms):
                k = 2 * idx + 1
                sign_k = -1.0 if (idx % 2 == 1) else 1.0
                total += sign_k * math.sin(k * u) / (k * k)
            return amp * (8.0 / (math.pi * math.pi)) * total
        if wf == "pulse":
            duty = 0.35
            total = duty
            for k in range(1, n_terms + 1):
                total += (2.0 / (math.pi * k)) * math.sin(math.pi * k * duty) * math.cos(k * u)
            return amp * total
        # Square wave: S_N(x) = (4A/pi) * sum_{k=0}^{N-1} sin((2k+1)*w*x) / (2k+1)
        for idx in range(n_terms):
            m = 2 * idx + 1
            total += math.sin(m * u) / m
        return amp * (4.0 / math.pi) * total

    term_counts: list[int] = [1]
    if n_max >= 3:
        term_counts.append(3)
    if n_max not in term_counts:
        term_counts.append(n_max)

    series_out: list[dict[str, Any]] = [
        {"label": f"Target {wf.title()} Wave", "points": target_pts},
    ]
    for nt in term_counts:
        lbl = "Fundamental (N=1)" if nt == 1 else f"Fourier Sum S_{nt}(x)"
        series_out.append({
            "label": lbl,
            "points": [{"x": x, "y": round(_fourier_at(x, nt), 6)} for x in xs],
        })

    return {
        "title": f"Fourier Series Approximation — {wf.title()} Wave (Up to N={n_max} Harmonics)",
        "waveform": wf,
        "harmonics": n_max,
        "x_min": x_min,
        "x_max": x_max,
        "x_label": "x (radians)" if abs(w - 1.0) < 1e-6 else "t",
        "y_label": "S_N(x)",
        "discrete": False,
        "samples": len(xs),
        "series": series_out,
        "source_note": f"Deterministic Fourier partial sums (N={', '.join(map(str, term_counts))}) showing convergence & Gibbs overshoot",
    }


def parse_mermaid_to_flowchart_spec(src: str) -> dict[str, Any] | None:
    """
    Safely parse simple Mermaid flowchart (`flowchart TD|LR`) syntax into structured nodes & edges
    with strict caps and zero HTML/script injection.
    """
    lines = [ln.strip() for ln in (src or "").splitlines() if ln.strip() and not ln.strip().startswith("%%")]
    if not lines:
        return None
    first = lines[0].lower()
    if not (first.startswith("flowchart ") or first.startswith("graph ")):
        return None
    direction = "LR" if "lr" in first or "rl" in first else "TD"

    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, str]] = []

    def _register_node(raw_tok: str) -> str:
        tok = raw_tok.strip()
        # Match ID[Label], ID(Label), ID{Decision}, ID((Start))
        m = re.match(r"^([A-Za-z0-9_]+)\s*(?:\(\((.+?)\)\)|\[(.+?)\]|\{(.+?)\}|\((.+?)\))?$", tok)
        if not m:
            nid = re.sub(r"[^A-Za-z0-9_]", "_", tok)[:24] or f"n{len(nodes)+1}"
            lbl = tok
            shape = "rect"
        else:
            nid = m.group(1)[:24]
            if m.group(2):
                lbl, shape = m.group(2), "pill"
            elif m.group(4):
                lbl, shape = m.group(4), "diamond"
            elif m.group(5):
                lbl, shape = m.group(5), "rounded"
            else:
                lbl, shape = m.group(3) or nid, "rect"
        if nid not in nodes and len(nodes) < MAX_DIAGRAM_NODES:
            nodes[nid] = {"id": nid, "label": sanitize_plain_text(lbl, 64), "shape": shape}
        return nid

    edge_re = re.compile(r"^(.+?)\s*(?:--+>\s*(?:\|([^|]+)\|\s*)?|-\.->\s*(?:\|([^|]+)\|\s*)?|-->\s*)(.+)$")
    for ln in lines[1:]:
        low = ln.lower()
        if low.startswith(("click ", "classdef ", "style ", "linkstyle ", "<script")):
            continue
        em = edge_re.match(ln)
        if em and len(edges) < MAX_DIAGRAM_EDGES:
            src_id = _register_node(em.group(1))
            dst_id = _register_node(em.group(4))
            elbl = sanitize_plain_text(em.group(2) or em.group(3) or "", 36)
            edges.append({"from": src_id, "to": dst_id, "label": elbl})
        elif "[" in ln or "{" in ln or "(" in ln:
            _register_node(ln)

    if not nodes:
        return None
    return {"direction": direction, "nodes": list(nodes.values()), "edges": edges}


def validate_visual_component(raw: Any) -> tuple[bool, dict[str, Any], str]:
    """
    Validate and sanitize a single ARIA Canvas component dict (version=1).
    Returns (ok, sanitized_component, error_reason).
    """
    if not isinstance(raw, dict):
        return False, {}, "Component must be a JSON object."

    ctype = str(raw.get("type") or "").strip().lower()
    if ctype not in ALLOWED_COMPONENT_TYPES:
        return False, {}, f"Unsupported component type: '{ctype}'"

    data = raw.get("data")
    if not isinstance(data, dict):
        data = {}

    title = sanitize_plain_text(raw.get("title") or data.get("title") or "", 120)

    if ctype == "math_graph":
        exprs = data.get("expressions")
        pre_series = data.get("series")
        x_min = float(data.get("x_min", -6.283185))
        x_max = float(data.get("x_max", 6.283185))
        discrete = bool(data.get("discrete", False))

        if isinstance(exprs, list) and exprs:
            samples = int(data.get("samples", 320))
            sampled = sample_math_graph(exprs, x_min=x_min, x_max=x_max, samples=samples, discrete=discrete)
        elif isinstance(pre_series, list) and pre_series:
            clean_s: list[dict[str, Any]] = []
            for s in pre_series[:MAX_CHART_SERIES]:
                if not isinstance(s, dict):
                    continue
                pts = s.get("points") or []
                clean_pts = []
                for pt in pts[:MAX_CHART_POINTS]:
                    if isinstance(pt, dict) and "x" in pt:
                        yv = pt.get("y")
                        clean_pts.append({"x": float(pt["x"]), "y": None if yv is None else float(yv)})
                if clean_pts:
                    clean_s.append({"label": sanitize_plain_text(s.get("label") or "Series", 80), "points": clean_pts})
            if not clean_s:
                return False, {}, "math_graph precomputed series contained no valid coordinate points."
            sampled = {
                "x_min": x_min,
                "x_max": x_max,
                "discrete": discrete,
                "samples": len(clean_s[0]["points"]),
                "series": clean_s,
                "source_note": sanitize_plain_text(data.get("source_note") or "", 160),
            }
        else:
            return False, {}, "math_graph requires valid mathematical expressions or series points."

        clean_data = {
            "title": title or sanitize_plain_text(data.get("title") or "Mathematical Plot", 120),
            "x_label": sanitize_plain_text(data.get("x_label") or ("n" if discrete else "x"), 40),
            "y_label": sanitize_plain_text(data.get("y_label") or "y", 40),
            "x_unit": sanitize_plain_text(data.get("x_unit") or "", 20),
            "y_unit": sanitize_plain_text(data.get("y_unit") or "", 20),
            **sampled,
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": "math_graph", "title": clean_data["title"], "data": clean_data}, ""

    if ctype in ("line_chart", "bar_chart", "pie_chart", "scatter_plot", "histogram"):
        labels = [sanitize_plain_text(x, 60) for x in (data.get("labels") or [])[:MAX_CHART_POINTS]]
        series_in = data.get("series") or []
        if not isinstance(series_in, list) or not series_in:
            # Support single values shorthand
            vals = data.get("values")
            if isinstance(vals, list) and vals:
                series_in = [{"name": title or "Series 1", "values": vals}]
            else:
                return False, {}, f"{ctype} requires non-empty 'series' or 'values'."
        clean_series: list[dict[str, Any]] = []
        for s in series_in[:MAX_CHART_SERIES]:
            if not isinstance(s, dict):
                continue
            vals_clean = []
            for v in (s.get("values") or [])[:MAX_CHART_POINTS]:
                if isinstance(v, dict) and "x" in v and "y" in v:
                    vals_clean.append({"x": float(v["x"]), "y": float(v["y"])})
                elif v is None:
                    vals_clean.append(None)
                else:
                    vals_clean.append(float(v))
            clean_series.append({"name": sanitize_plain_text(s.get("name") or "Series", 60), "values": vals_clean})
        if not clean_series:
            return False, {}, "No valid numerical chart series found."
        clean_data = {
            "title": title or sanitize_plain_text(data.get("title") or "Data Chart", 120),
            "x_label": sanitize_plain_text(data.get("x_label") or "", 40),
            "y_label": sanitize_plain_text(data.get("y_label") or "", 40),
            "unit": sanitize_plain_text(data.get("unit") or "", 24),
            "illustrative": bool(data.get("illustrative", False)),
            "source_note": sanitize_plain_text(data.get("source_note") or "", 120),
            "labels": labels,
            "series": clean_series,
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": ctype, "title": clean_data["title"], "data": clean_data}, ""

    if ctype == "educational_diagram":
        kind = str(data.get("kind") or "process").strip().lower()
        if kind not in ALLOWED_DIAGRAM_KINDS:
            kind = "process"
        clean_data = {
            "kind": kind,
            "title": title or kind.replace("_", " ").title(),
            "caption": sanitize_plain_text(data.get("caption") or "", 240),
            "items": [sanitize_plain_text(i, 64) for i in (data.get("items") or [])[:24]],
            "values": [float(v) if isinstance(v, (int, float)) else sanitize_plain_text(v, 24) for v in (data.get("values") or [])[:24]],
            "levels": [
                {"label": sanitize_plain_text(lv.get("label"), 48), "detail": sanitize_plain_text(lv.get("detail"), 80)}
                for lv in (data.get("levels") or [])[:10]
                if isinstance(lv, dict)
            ],
            "highlight": sanitize_plain_text(data.get("highlight") or "", 48),
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": ctype, "title": clean_data["title"], "data": clean_data}, ""

    if ctype == "flowchart":
        nodes_in = data.get("nodes") or []
        edges_in = data.get("edges") or []
        if isinstance(data.get("mermaid"), str) and not nodes_in:
            parsed = parse_mermaid_to_flowchart_spec(data["mermaid"])
            if not parsed:
                return False, {}, "Invalid or empty flowchart definition."
            nodes_in = parsed["nodes"]
            edges_in = parsed["edges"]
            data["direction"] = parsed["direction"]
        if not isinstance(nodes_in, list) or not nodes_in:
            return False, {}, "Flowchart requires non-empty nodes."
        clean_nodes = []
        seen_ids: set[str] = set()
        for idx, n in enumerate(nodes_in[:MAX_DIAGRAM_NODES], 1):
            if not isinstance(n, dict):
                continue
            nid = sanitize_plain_text(n.get("id") or f"n{idx}", 32)
            seen_ids.add(nid)
            shape = str(n.get("shape") or "rect").lower()
            if shape not in ("rect", "rounded", "diamond", "pill"):
                shape = "rect"
            clean_nodes.append({
                "id": nid,
                "label": sanitize_plain_text(n.get("label") or nid, 64),
                "shape": shape,
            })
        clean_edges = []
        for e in (edges_in or [])[:MAX_DIAGRAM_EDGES]:
            if not isinstance(e, dict):
                continue
            fr = sanitize_plain_text(e.get("from"), 32)
            to = sanitize_plain_text(e.get("to"), 32)
            if fr in seen_ids and to in seen_ids:
                clean_edges.append({"from": fr, "to": to, "label": sanitize_plain_text(e.get("label") or "", 40)})
        clean_data = {
            "title": title or "Workflow Flowchart",
            "direction": "LR" if str(data.get("direction") or "TD").upper() == "LR" else "TD",
            "nodes": clean_nodes,
            "edges": clean_edges,
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": "flowchart", "title": clean_data["title"], "data": clean_data}, ""

    if ctype in ("interactive_calculator", "interactive_demo"):
        tpl = str(data.get("template") or "").strip().lower()
        if tpl not in ALLOWED_WIDGET_TEMPLATES:
            return False, {}, f"Interactive widget template '{tpl}' is not in the trusted ARIA widget registry."
        clean_params = {}
        raw_p = data.get("params") or {}
        if isinstance(raw_p, dict):
            for k, v in list(raw_p.items())[:16]:
                sk = sanitize_plain_text(k, 40)
                if isinstance(v, (int, float, bool)):
                    clean_params[sk] = v
                elif isinstance(v, list):
                    clean_params[sk] = [v_i if isinstance(v_i, (int, float)) else sanitize_plain_text(v_i, 24) for v_i in v[:20]]
                else:
                    clean_params[sk] = sanitize_plain_text(v, 80)
        clean_data = {
            "template": tpl,
            "title": title or tpl.replace("_", " ").title(),
            "params": clean_params,
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": ctype, "title": clean_data["title"], "data": clean_data}, ""

    # Fallback sanitized passthrough for text/table/task_result/artifact_card/markdown/code_block/math_formula
    return True, {
        "version": COMPONENT_SCHEMA_VERSION,
        "type": ctype,
        "title": title,
        "data": {k: (sanitize_plain_text(v, MAX_TEXT_LEN) if isinstance(v, str) else v) for k, v in data.items()},
    }, ""

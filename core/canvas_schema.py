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

_RESERVED_MATH_IDENTIFIERS = {
    "eval", "exec", "window", "document", "globalthis", "function",
    "constructor", "__proto__", "prototype", "__import__", "__builtins__",
    "open", "getattr", "setattr", "globals", "locals", "compile",
}

INTERACTIVE_MATH_WIDGET_TEMPLATES = {
    "function_explorer",
    "fourier_explorer",
    "wave_explorer",
    "exponential_explorer",
    "normal_explorer",
}

ALLOWED_DIAGRAM_KINDS = {
    "array", "stack", "queue", "linked_list", "doubly_linked_list",
    "binary_tree", "bst", "avl_tree", "heap", "graph", "hash_table",
    "memory_hierarchy", "cache_mapping", "cpu_datapath", "pipeline", "registers",
    "continuous_signal", "discrete_signal", "block_diagram", "time_shift", "convolution",
    "process", "timeline", "layers", "comparison",
    "concept_map", "schematic", "architecture", "network", "workflow", "state_machine",
}

_DIAGRAM_KIND_ALIASES: dict[str, str] = {
    "concept_diagram": "concept_map",
    "conceptmap": "concept_map",
    "concept": "concept_map",
    "conceptual": "concept_map",
    "mind_map": "concept_map",
    "mindmap": "concept_map",
    "diagram": "concept_map",
    "diagrammatic": "concept_map",
    "diagramatic": "concept_map",
    "digramatic": "concept_map",
    "illustration": "concept_map",
    "visual": "concept_map",
    "schematically": "schematic",
    "schematic_diagram": "schematic",
    "circuit_diagram": "schematic",
    "system_architecture": "architecture",
    "architecture_diagram": "architecture",
    "arch": "architecture",
    "block": "block_diagram",
    "blocks": "block_diagram",
    "flow": "process",
    "flowchart": "process",
    "tree": "binary_tree",
    "linkedlist": "linked_list",
    "hashtable": "hash_table",
    "stack_queue": "stack",
}

ALLOWED_WIDGET_TEMPLATES = {
    "function_explorer",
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

MAX_RESPONSE_BLOCKS = 8
MAX_QUIZ_QUESTIONS = 12
MAX_FLASHCARDS = 24
MAX_METRICS = 12
MAX_COMPARISON_ITEMS = 6
MAX_CHART_POINTS = 1000
MAX_CHART_SERIES = 8
MAX_DIAGRAM_NODES = 60
MAX_DIAGRAM_EDGES = 120
MAX_TEXT_LEN = 12000

COMPONENT_REGISTRY: dict[str, dict[str, Any]] = {
    "markdown": {
        "type": "markdown",
        "capabilities": ["markdown"],
        "required_fields": ["content"],
        "limits": {"max_text_len": MAX_TEXT_LEN},
        "persistence": "static",
        "renderer": "AriaMarkdown",
    },
    "math_formula": {
        "type": "math_formula",
        "capabilities": ["mathematics"],
        "required_fields": ["latex|formula"],
        "limits": {"max_text_len": 2000},
        "persistence": "static",
        "renderer": "katex",
    },
    "code_block": {
        "type": "code_block",
        "capabilities": ["code"],
        "required_fields": ["code"],
        "limits": {"max_text_len": MAX_TEXT_LEN},
        "persistence": "static",
        "renderer": "AriaMarkdown",
    },
    "data_table": {
        "type": "data_table",
        "capabilities": ["data_table"],
        "required_fields": ["columns", "rows"],
        "limits": {},
        "persistence": "static",
        "renderer": "AriaCanvas.table",
    },
    "task_result": {
        "type": "task_result",
        "capabilities": ["task_result"],
        "required_fields": ["overall_status"],
        "limits": {},
        "persistence": "static",
        "renderer": "AriaCanvas.task_result",
    },
    "artifact_card": {
        "type": "artifact_card",
        "capabilities": ["artifact"],
        "required_fields": ["file_path|filename"],
        "limits": {},
        "persistence": "static",
        "renderer": "AriaCanvas.artifact",
    },
    "line_chart": {
        "type": "line_chart",
        "capabilities": ["data_chart"],
        "required_fields": ["series|values"],
        "limits": {"max_points": MAX_CHART_POINTS, "max_series": MAX_CHART_SERIES},
        "persistence": "static",
        "renderer": "AriaCanvasCharts",
    },
    "bar_chart": {
        "type": "bar_chart",
        "capabilities": ["data_chart"],
        "required_fields": ["series|values"],
        "limits": {"max_points": MAX_CHART_POINTS, "max_series": MAX_CHART_SERIES},
        "persistence": "static",
        "renderer": "AriaCanvasCharts",
    },
    "pie_chart": {
        "type": "pie_chart",
        "capabilities": ["data_chart"],
        "required_fields": ["series|values"],
        "limits": {"max_points": MAX_CHART_POINTS, "max_series": 1},
        "persistence": "static",
        "renderer": "AriaCanvasCharts",
    },
    "donut_chart": {
        "type": "donut_chart",
        "capabilities": ["data_chart"],
        "required_fields": ["series|values"],
        "limits": {"max_points": MAX_CHART_POINTS, "max_series": 1},
        "persistence": "static",
        "renderer": "AriaCanvasCharts",
    },
    "scatter_plot": {
        "type": "scatter_plot",
        "capabilities": ["data_chart"],
        "required_fields": ["series|values"],
        "limits": {"max_points": MAX_CHART_POINTS, "max_series": MAX_CHART_SERIES},
        "persistence": "static",
        "renderer": "AriaCanvasCharts",
    },
    "histogram": {
        "type": "histogram",
        "capabilities": ["data_chart"],
        "required_fields": ["series|values"],
        "limits": {"max_points": MAX_CHART_POINTS, "max_series": MAX_CHART_SERIES},
        "persistence": "static",
        "renderer": "AriaCanvasCharts",
    },
    "math_graph": {
        "type": "math_graph",
        "capabilities": ["mathematical_graph", "diagram"],
        "required_fields": ["series|expressions"],
        "limits": {"max_points": MAX_CHART_POINTS, "max_series": MAX_CHART_SERIES},
        "persistence": "static",
        "renderer": "AriaCanvasCharts",
    },
    "educational_diagram": {
        "type": "educational_diagram",
        "aliases": [
            "diagram",
            "concept_diagram",
            "concept_map",
            "mind_map",
            "schematic",
            "diagrammatic",
            "illustration",
            "architecture_diagram",
        ],
        "capabilities": ["diagram"],
        "required_fields": ["kind"],
        "limits": {"max_nodes": MAX_DIAGRAM_NODES, "max_edges": MAX_DIAGRAM_EDGES},
        "persistence": "static",
        "renderer": "AriaCanvasDiagrams",
    },
    "flowchart": {
        "type": "flowchart",
        "aliases": ["process_diagram", "workflow_diagram"],
        "capabilities": ["flowchart"],
        "required_fields": ["nodes"],
        "limits": {"max_nodes": MAX_DIAGRAM_NODES, "max_edges": MAX_DIAGRAM_EDGES},
        "persistence": "static",
        "renderer": "AriaCanvasDiagrams",
    },
    "interactive_calculator": {
        "type": "interactive_calculator",
        "capabilities": ["interactive_widget"],
        "required_fields": ["template"],
        "limits": {},
        "persistence": "interactive_state",
        "renderer": "AriaCanvasWidgets",
    },
    "interactive_demo": {
        "type": "interactive_demo",
        "capabilities": ["interactive_widget"],
        "conditional_capabilities": {"mathematical_graph": sorted(INTERACTIVE_MATH_WIDGET_TEMPLATES)},
        "required_fields": ["template"],
        "limits": {},
        "persistence": "interactive_state",
        "renderer": "AriaCanvasWidgets",
    },
    "interactive_widget": {
        "type": "interactive_widget",
        "aliases": ["widget"],
        "capabilities": ["interactive_widget"],
        "conditional_capabilities": {"mathematical_graph": sorted(INTERACTIVE_MATH_WIDGET_TEMPLATES)},
        "required_fields": ["widget_type|template"],
        "limits": {"max_points": MAX_CHART_POINTS, "max_parameters": 8},
        "persistence": "interactive_state",
        "renderer": "AriaCanvasWidgets",
    },
    "comparison": {
        "type": "comparison",
        "capabilities": ["comparison"],
        "required_fields": ["items(>=2)"],
        "limits": {"max_items": MAX_COMPARISON_ITEMS},
        "persistence": "static",
        "renderer": "AriaCanvas.comparison",
    },
    "metric_summary": {
        "type": "metric_summary",
        "capabilities": ["metric_summary"],
        "required_fields": ["metrics"],
        "limits": {"max_metrics": MAX_METRICS},
        "persistence": "static",
        "renderer": "AriaCanvas.metrics",
    },
    "timeline": {
        "type": "timeline",
        "capabilities": ["timeline"],
        "required_fields": ["steps"],
        "limits": {"max_steps": 16},
        "persistence": "static",
        "renderer": "AriaCanvas.timeline",
    },
    "quiz": {
        "type": "quiz",
        "capabilities": ["quiz", "interactive_widget"],
        "required_fields": ["questions"],
        "limits": {"max_questions": MAX_QUIZ_QUESTIONS},
        "persistence": "interactive_state",
        "renderer": "AriaCanvas.quiz",
    },
    "flashcards": {
        "type": "flashcards",
        "capabilities": ["flashcards", "interactive_widget"],
        "required_fields": ["cards"],
        "limits": {"max_cards": MAX_FLASHCARDS},
        "persistence": "interactive_state",
        "renderer": "AriaCanvas.flashcards",
    },
    "image_gallery": {
        "type": "image_gallery",
        "capabilities": ["image_gallery"],
        "required_fields": ["images"],
        "limits": {"max_images": 12},
        "persistence": "static",
        "renderer": "AriaCanvas.gallery",
    },
}

ALLOWED_COMPONENT_TYPES = set(COMPONENT_REGISTRY.keys())

_TYPE_ALIASES: dict[str, str] = {}
for _canon_type, _spec in COMPONENT_REGISTRY.items():
    _TYPE_ALIASES[_canon_type] = _canon_type
    for _alias in _spec.get("aliases", []):
        _TYPE_ALIASES[str(_alias).lower()] = _canon_type


def normalize_diagram_kind(raw_kind: Any) -> str:
    """Resolve raw or LLM-coined diagram kinds onto ALLOWED_DIAGRAM_KINDS."""
    k = re.sub(r"[\s\-]+", "_", str(raw_kind or "process").strip().lower())
    k = _DIAGRAM_KIND_ALIASES.get(k, k)
    return k if k in ALLOWED_DIAGRAM_KINDS else "process"


def coerce_diagram_nodes_and_edges(
    data: dict[str, Any],
    *,
    ctype: str = "educational_diagram",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Deterministically coerce 4B-generated node/edge variants into clean
    Canvas node & edge lists:
      - node lists from `nodes|blocks|concepts|elements|states` (or `steps` for flowcharts/with edges)
      - string nodes -> {"id": "n1", "label": ...}
      - node labels from `label|name|title|text`
      - edges from `edges|connections|links` using `from|source|src|start` & `to|target|dst|end` or `[u, v]`
      - resolves label-based edge references onto node IDs and synthesizes nodes from orphaned edges if needed
    """
    if not isinstance(data, dict):
        return [], []

    raw_nodes = (
        data.get("nodes")
        or data.get("blocks")
        or data.get("concepts")
        or data.get("elements")
        or data.get("states")
        or []
    )
    raw_edges = (
        data.get("edges")
        or data.get("connections")
        or data.get("links")
        or []
    )
    if not raw_nodes and data.get("steps") and (ctype == "flowchart" or bool(raw_edges)):
        raw_nodes = data.get("steps")

    clean_nodes: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    label_to_id: dict[str, str] = {}
    default_shape = "rect" if ctype == "flowchart" else ""
    valid_shapes = ("rect", "rounded", "diamond", "pill") if ctype == "flowchart" else ("rect", "rounded", "circle", "junction", "pill", "diamond")
    label_max = 160 if ctype == "flowchart" else 120

    if isinstance(raw_nodes, list):
        for idx, n in enumerate(raw_nodes, 1):
            if isinstance(n, str):
                lbl = sanitize_plain_text(n, label_max)
                if not lbl:
                    continue
                nid = f"n{idx}"
                while nid in seen_ids:
                    nid = f"{nid}_x"
                seen_ids.add(nid)
                n_obj: dict[str, Any] = {"id": nid, "label": lbl}
                if default_shape:
                    n_obj["shape"] = default_shape
                clean_nodes.append(n_obj)
                label_to_id.setdefault(lbl.lower(), nid)
            elif isinstance(n, dict):
                base_nid = sanitize_plain_text(n.get("id") or n.get("key") or f"n{idx}", 32) or f"n{idx}"
                nid = base_nid
                if nid in seen_ids:
                    suf = 2
                    while f"{base_nid}_{suf}" in seen_ids:
                        suf += 1
                    nid = f"{base_nid}_{suf}"
                seen_ids.add(nid)
                raw_lbl = n.get("label") or n.get("name") or n.get("title") or n.get("text") or nid
                lbl = sanitize_plain_text(raw_lbl, label_max) or nid
                n_obj = {"id": nid, "label": lbl}
                if n.get("detail"):
                    n_obj["detail"] = sanitize_plain_text(n.get("detail"), 240)
                if n.get("group") and ctype == "flowchart":
                    n_obj["group"] = sanitize_plain_text(n.get("group"), 32)
                shp = str(n.get("shape") or default_shape).lower().strip()
                if shp in valid_shapes:
                    n_obj["shape"] = shp
                clean_nodes.append(n_obj)
                label_to_id.setdefault(lbl.lower(), nid)

    raw_edge_tuples: list[tuple[str, str, str, bool, bool]] = []
    if isinstance(raw_edges, list):
        for e in raw_edges:
            if isinstance(e, dict):
                fr = sanitize_plain_text(e.get("from") or e.get("source") or e.get("src") or e.get("start") or "", 120)
                to = sanitize_plain_text(e.get("to") or e.get("target") or e.get("dst") or e.get("end") or "", 120)
                elbl = sanitize_plain_text(e.get("label") or "", 64 if ctype == "flowchart" else 48)
                directed = bool(e.get("directed", True))
                dashed = bool(e.get("dashed", False))
            elif isinstance(e, (list, tuple)) and len(e) >= 2:
                fr = sanitize_plain_text(e[0], 120)
                to = sanitize_plain_text(e[1], 120)
                elbl = sanitize_plain_text(e[2] if len(e) >= 3 else "", 64 if ctype == "flowchart" else 48)
                directed = True
                dashed = False
            else:
                continue
            if fr and to:
                raw_edge_tuples.append((fr, to, elbl, directed, dashed))

    if not clean_nodes and raw_edge_tuples:
        for fr, to, _, _, _ in raw_edge_tuples:
            for endpoint in (fr, to):
                if endpoint not in seen_ids and endpoint.lower() not in label_to_id:
                    nid = sanitize_plain_text(f"n{len(clean_nodes) + 1}", 32)
                    seen_ids.add(nid)
                    label_to_id[endpoint.lower()] = nid
                    n_obj = {"id": nid, "label": sanitize_plain_text(endpoint, label_max)}
                    if default_shape:
                        n_obj["shape"] = default_shape
                    clean_nodes.append(n_obj)

    clean_edges: list[dict[str, Any]] = []
    for fr, to, elbl, directed, dashed in raw_edge_tuples:
        fr_id = fr[:32] if fr[:32] in seen_ids else label_to_id.get(fr.lower(), fr[:32])
        to_id = to[:32] if to[:32] in seen_ids else label_to_id.get(to.lower(), to[:32])
        if ctype == "flowchart" and (fr_id not in seen_ids or to_id not in seen_ids):
            continue
        edge_obj: dict[str, Any] = {"from": fr_id, "to": to_id, "label": elbl}
        if ctype != "flowchart":
            edge_obj["directed"] = directed
            if dashed:
                edge_obj["dashed"] = True
        clean_edges.append(edge_obj)

    return clean_nodes, clean_edges


def normalize_component_type(raw_type: Any) -> str:
    """Resolve legacy/shorthand aliases onto a canonical ARIA Canvas component type."""
    key = str(raw_type or "").strip().lower()
    return _TYPE_ALIASES.get(key, key)


def get_component_capabilities(comp: dict[str, Any]) -> set[str]:
    """Return declared semantic deliverable capabilities satisfied by a validated Canvas component."""
    if not isinstance(comp, dict):
        return set()
    ctype = normalize_component_type(comp.get("type"))
    spec = COMPONENT_REGISTRY.get(ctype)
    if not spec:
        return set()
    caps = set(spec.get("capabilities") or [])
    cond = spec.get("conditional_capabilities") or {}
    if cond:
        data = comp.get("data") if isinstance(comp.get("data"), dict) else {}
        tpl = str(data.get("widget_type") or data.get("template") or "").strip().lower()
        for cap_name, templates in cond.items():
            if tpl in templates:
                caps.add(cap_name)
    return caps


def get_component_visualization_families(comp: dict[str, Any]) -> set[str]:
    """Return the visualization taxonomy families accurately represented by a validated component."""
    from core.contracts import VisualizationFamily

    if not isinstance(comp, dict):
        return set()
    ctype = normalize_component_type(comp.get("type"))
    data = comp.get("data") if isinstance(comp.get("data"), dict) else {}
    if ctype == "bar_chart":
        return {VisualizationFamily.CATEGORICAL_COMPARISON}
    if ctype == "line_chart":
        return {VisualizationFamily.TIME_SERIES, VisualizationFamily.CATEGORICAL_COMPARISON}
    if ctype in ("pie_chart", "donut_chart"):
        return {VisualizationFamily.PROPORTIONAL_BREAKDOWN}
    if ctype == "histogram":
        return {VisualizationFamily.FREQUENCY_DISTRIBUTION}
    if ctype == "scatter_plot":
        return {VisualizationFamily.CORRELATION_SCATTER}
    if ctype == "math_graph":
        if bool(data.get("discrete", False)):
            return {VisualizationFamily.DISCRETE_SEQUENCE, VisualizationFamily.PROBABILITY_DISTRIBUTION, VisualizationFamily.CONTINUOUS_FUNCTION}
        return {VisualizationFamily.CONTINUOUS_FUNCTION, VisualizationFamily.PROBABILITY_DISTRIBUTION}
    if ctype == "flowchart":
        return {VisualizationFamily.PROCESS_FLOWCHART, VisualizationFamily.HIERARCHICAL_DIAGRAM}
    if ctype == "educational_diagram":
        kind = str(data.get("kind") or "").strip().lower()
        if kind in ("binary_tree", "bst", "avl_tree", "heap", "memory_hierarchy", "layers"):
            return {VisualizationFamily.HIERARCHICAL_DIAGRAM, VisualizationFamily.STRUCTURAL_DIAGRAM}
        return {VisualizationFamily.STRUCTURAL_DIAGRAM, VisualizationFamily.HIERARCHICAL_DIAGRAM}
    if ctype == "comparison":
        return {VisualizationFamily.CATEGORICAL_COMPARISON}
    if ctype in ("interactive_widget", "interactive_demo", "interactive_calculator"):
        tpl = str(data.get("widget_type") or data.get("template") or "").strip().lower()
        if tpl in INTERACTIVE_MATH_WIDGET_TEMPLATES:
            return {
                VisualizationFamily.INTERACTIVE_EXPLORER,
                VisualizationFamily.CONTINUOUS_FUNCTION,
                VisualizationFamily.PROBABILITY_DISTRIBUTION,
            }
        return {VisualizationFamily.EDUCATIONAL_SIMULATION, VisualizationFamily.INTERACTIVE_EXPLORER}
    if ctype in ("quiz", "flashcards"):
        return {VisualizationFamily.EDUCATIONAL_SIMULATION}
    return set()


def get_public_component_registry() -> dict[str, Any]:
    """Authoritative versioned registry snapshot shared with frontend renderer & verification."""
    return {
        "version": COMPONENT_SCHEMA_VERSION,
        "components": {k: dict(v) for k, v in COMPONENT_REGISTRY.items()},
        "aliases": dict(_TYPE_ALIASES),
        "widget_templates": sorted(ALLOWED_WIDGET_TEMPLATES),
        "interactive_math_templates": sorted(INTERACTIVE_MATH_WIDGET_TEMPLATES),
        "diagram_kinds": sorted(ALLOWED_DIAGRAM_KINDS),
        "safe_math_functions": sorted(_SAFE_FUNCS.keys()),
        "safe_math_constants": sorted(_SAFE_CONSTS.keys()),
        "limits": {
            "max_response_blocks": MAX_RESPONSE_BLOCKS,
            "max_chart_points": MAX_CHART_POINTS,
            "max_chart_series": MAX_CHART_SERIES,
            "max_diagram_nodes": MAX_DIAGRAM_NODES,
            "max_diagram_edges": MAX_DIAGRAM_EDGES,
            "max_text_len": MAX_TEXT_LEN,
        },
    }

_UNSAFE_HTML_RE = re.compile(
    r"<\s*(?:script|iframe|object|embed|svg|style|link|meta|form)\b"
    r"|\bon(?:abort|animation\w*|auxclick|before\w*|blur|cancel|canplay\w*|change|click|close|contextmenu|copy|cuechange|cut|dblclick|drag\w*|durationchange|emptied|ended|error|focus\w*|formdata|gotpointercapture|input|invalid|key\w*|load\w*|lostpointercapture|mouse\w*|paste|pause|play\w*|pointer\w*|progress|ratechange|reset|resize|scroll\w*|securitypolicyviolation|seek\w*|select\w*|slotchange|stalled|submit|suspend|timeupdate|toggle|touch\w*|transition\w*|volumechange|waiting|wheel)\s*="
    r"|javascript:|vbscript:",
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
    if not (math.isfinite(x) and math.isfinite(mu) and math.isfinite(sigma)) or sigma <= 0:
        raise ValueError("normpdf requires finite args and sigma > 0")
    z = (x - mu) / sigma
    return math.exp(-0.5 * z * z) / (sigma * math.sqrt(2.0 * math.pi))


def _safe_factorial(n: float) -> float:
    if not math.isfinite(n) or n < 0 or n > 170 or abs(n - round(n)) > 1e-6:
        raise ValueError("factorial requires integer in [0, 170]")
    return float(math.factorial(int(round(n))))


def _safe_comb(n: float, k: float) -> float:
    if not (math.isfinite(n) and math.isfinite(k)) or abs(n - round(n)) > 1e-6 or abs(k - round(k)) > 1e-6:
        raise ValueError("comb requires integer arguments")
    ni, ki = int(round(n)), int(round(k))
    if ni < 0 or ni > 500:
        raise ValueError("comb n must be in [0, 500]")
    if ki < 0 or ki > ni:
        return 0.0
    return float(math.comb(ni, ki))


def _safe_gamma(z: float) -> float:
    if not math.isfinite(z) or z <= 0 or z > 170:
        raise ValueError("gamma domain error")
    return math.gamma(z)


def _safe_lgamma(z: float) -> float:
    if not math.isfinite(z) or z <= 0 or z > 1e6:
        raise ValueError("lgamma domain error")
    return math.lgamma(z)


def _poisson_pmf(k: float, lam: float = 1.0) -> float:
    if not (math.isfinite(k) and math.isfinite(lam)) or lam < 0 or abs(k - round(k)) > 1e-6:
        return math.nan
    ki = int(round(k))
    if ki < 0 or ki > 5000:
        return 0.0
    if lam == 0.0:
        return 1.0 if ki == 0 else 0.0
    return math.exp(ki * math.log(lam) - lam - math.lgamma(ki + 1))


def _binomial_pmf(k: float, n: float = 10.0, p: float = 0.5) -> float:
    if not (math.isfinite(k) and math.isfinite(n) and math.isfinite(p)):
        return math.nan
    if abs(k - round(k)) > 1e-6 or abs(n - round(n)) > 1e-6 or n < 0 or n > 5000 or p < 0 or p > 1:
        return math.nan
    ni, ki = int(round(n)), int(round(k))
    if ki < 0 or ki > ni:
        return 0.0
    if p == 0.0:
        return 1.0 if ki == 0 else 0.0
    if p == 1.0:
        return 1.0 if ki == ni else 0.0
    return math.exp(math.lgamma(ni + 1) - math.lgamma(ki + 1) - math.lgamma(ni - ki + 1) + ki * math.log(p) + (ni - ki) * math.log(1.0 - p))


def _geometric_pmf(k: float, p: float = 0.5) -> float:
    if not (math.isfinite(k) and math.isfinite(p)) or abs(k - round(k)) > 1e-6 or p <= 0 or p > 1:
        return math.nan
    ki = int(round(k))
    if ki < 1 or ki > 10000:
        return 0.0
    if p == 1.0:
        return 1.0 if ki == 1 else 0.0
    return math.exp((ki - 1) * math.log(1.0 - p) + math.log(p))


def _exponential_pdf(x: float, lam: float = 1.0) -> float:
    if not (math.isfinite(x) and math.isfinite(lam)) or lam <= 0:
        return math.nan
    return lam * math.exp(-lam * x) if x >= 0 else 0.0


def _exponential_cdf(x: float, lam: float = 1.0) -> float:
    if not (math.isfinite(x) and math.isfinite(lam)) or lam <= 0:
        return math.nan
    return 1.0 - math.exp(-lam * x) if x >= 0 else 0.0


def _normal_cdf(x: float, mu: float = 0.0, sigma: float = 1.0) -> float:
    if not (math.isfinite(x) and math.isfinite(mu) and math.isfinite(sigma)) or sigma <= 0:
        return math.nan
    return 0.5 * (1.0 + math.erf((x - mu) / (sigma * math.sqrt(2.0))))


def _poisson_cdf(k: float, lam: float = 1.0) -> float:
    if not (math.isfinite(k) and math.isfinite(lam)) or lam < 0:
        return math.nan
    ki = int(math.floor(k))
    if ki < 0:
        return 0.0
    if ki > 2000:
        return 1.0
    total = 0.0
    for j in range(ki + 1):
        v = _poisson_pmf(float(j), lam)
        if math.isfinite(v):
            total += v
    return min(1.0, total)


def _binomial_cdf(k: float, n: float = 10.0, p: float = 0.5) -> float:
    if not (math.isfinite(k) and math.isfinite(n) and math.isfinite(p)) or abs(n - round(n)) > 1e-6 or n < 0 or n > 2000 or p < 0 or p > 1:
        return math.nan
    ki = int(math.floor(k))
    ni = int(round(n))
    if ki < 0:
        return 0.0
    if ki >= ni:
        return 1.0
    total = 0.0
    for j in range(ki + 1):
        v = _binomial_pmf(float(j), float(ni), p)
        if math.isfinite(v):
            total += v
    return min(1.0, total)


def _geometric_cdf(k: float, p: float = 0.5) -> float:
    if not (math.isfinite(k) and math.isfinite(p)) or p <= 0 or p > 1:
        return math.nan
    ki = int(math.floor(k))
    if ki < 1:
        return 0.0
    if p == 1.0:
        return 1.0
    return min(1.0, 1.0 - math.pow(1.0 - p, ki))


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
    "round": round,
    "max": max,
    "min": min,
    "pow": pow,
    "factorial": _safe_factorial,
    "comb": _safe_comb,
    "gamma": _safe_gamma,
    "lgamma": _safe_lgamma,
    "erf": math.erf,
    "normpdf": _normpdf,
    "normal_pdf": _normpdf,
    "normcdf": _normal_cdf,
    "normal_cdf": _normal_cdf,
    "poisson_pmf": _poisson_pmf,
    "poisson_cdf": _poisson_cdf,
    "binomial_pmf": _binomial_pmf,
    "binomial_cdf": _binomial_cdf,
    "geometric_pmf": _geometric_pmf,
    "geometric_cdf": _geometric_cdf,
    "exponential_pdf": _exponential_pdf,
    "exponential_cdf": _exponential_cdf,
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


_SCI_NOT_RE = re.compile(r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?[eE][+-]?\d+)\b")


def _preprocess_math_expr(expr: str, extra_vars: set[str] | None = None, variable: str = "x") -> str:
    s = (expr or "").strip()
    s = re.sub(
        r"^\s*(?:[a-zA-Z_][a-zA-Z0-9_]{0,15}(?:\s*\(\s*[a-zA-Z_][a-zA-Z0-9_]{0,15}\s*\))?)\s*=\s*",
        "",
        s,
        flags=re.IGNORECASE,
    )
    s = s.replace("^", "**").replace("×", "*").replace("÷", "/").replace("−", "-").replace("·", "*").replace("⋅", "*").replace("•", "*")

    # Protect scientific notation (e.g. 1e-3, 2.5E+4) before implicit multiplication or coeff splitting
    sci_tokens: list[str] = []

    def _stash_sci(m: re.Match[str]) -> str:
        idx = len(sci_tokens)
        sci_tokens.append(m.group(1))
        return f"@@SCI{idx}@@"

    s = _SCI_NOT_RE.sub(_stash_sci, s)
    s = re.sub(r"(\d)\s*(?=[a-zA-Z\(])", r"\1*", s)
    s = re.sub(r"\)\s*(?=[0-9a-zA-Z\(])", r")*", s)
    # Restore scientific notation tokens
    for idx, tok in enumerate(sci_tokens):
        s = s.replace(f"@@SCI{idx}@@", tok)

    indep = variable or "x"
    single_vars = {v for v in ((extra_vars or set()) | {indep}) if len(v) == 1}
    if extra_vars and len(indep) == 1:
        known = _SAFE_FUNCS.keys() | _SAFE_CONSTS.keys() | set(extra_vars) | {indep}

        def _split_coeff(m: re.Match[str]) -> str:
            tok = m.group(0)
            c, v = m.group(1), m.group(2)
            if tok not in known and c in single_vars and v == indep:
                return f"{c}*{v}"
            return tok

        s = re.sub(rf"\b([a-zA-Z])({re.escape(indep)})\b", _split_coeff, s)
    return s


def _validate_param_name(name: str) -> str:
    pid = str(name or "").strip()
    if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]{0,15}$", pid):
        raise ValueError(f"Invalid parameter identifier '{pid}'")
    if pid.lower() in _RESERVED_MATH_IDENTIFIERS or pid in _SAFE_CONSTS:
        raise ValueError(f"Reserved symbol cannot be used as parameter: '{pid}'")
    return pid


class SafeMathExpression:
    """Compiled AST math expression safe for repeated deterministic & parameterized sampling."""

    def __init__(
        self,
        expr: str,
        extra_vars: set[str] | list[str] | tuple[str, ...] | None = None,
        variable: str = "x",
    ) -> None:
        raw = (expr or "").strip()
        if not raw or len(raw) > 200:
            raise ValueError("Expression must be 1..200 characters")
        self.variable: str = _validate_param_name(variable or "x")
        self.extra_vars: set[str] = {_validate_param_name(v) for v in (extra_vars or [])}
        cleaned = _preprocess_math_expr(raw, extra_vars=self.extra_vars, variable=self.variable)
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
            if node.id not in (self.variable, *self.extra_vars, *_SAFE_FUNCS.keys(), *_SAFE_CONSTS.keys()):
                raise ValueError(f"Unknown symbol '{node.id}'")
        elif isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            self._validate_node(node.operand, depth + 1)
        elif isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            self._validate_node(node.left, depth + 1)
            self._validate_node(node.right, depth + 1)
        elif isinstance(node, ast.Call):
            if (
                not isinstance(node.func, ast.Name)
                or node.func.id not in _SAFE_FUNCS
                or node.func.id == self.variable
                or node.func.id in self.extra_vars
                or node.keywords
            ):
                raise ValueError("Unsupported function call")
            if len(node.args) > 4:
                raise ValueError("Too many function arguments")
            for arg in node.args:
                self._validate_node(arg, depth + 1)
        else:
            raise ValueError(f"Disallowed AST construct: {type(node).__name__}")

    def eval(self, env: dict[str, float] | None = None) -> float | None:
        """Evaluate expression using a single environment dict binding independent variable + parameters + constants."""
        env_map = env or {}
        var_val = float(env_map.get(self.variable, 0.0))
        return self.eval_at(var_val, params=env_map)

    def evaluate(self, env: dict[str, float] | None = None) -> float | None:
        return self.eval(env)

    def eval_at(self, var_val: float, params: dict[str, float] | None = None) -> float | None:
        p_map = params or {}

        def _run(node: ast.AST) -> float:
            if isinstance(node, ast.Expression):
                return _run(node.body)
            if isinstance(node, ast.Constant):
                return float(node.value)
            if isinstance(node, ast.Name):
                if node.id == self.variable:
                    return float(var_val)
                if node.id in self.extra_vars:
                    return float(p_map.get(node.id, 0.0))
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
                fn_id = node.func.id  # type: ignore[attr-defined]
                fn = _SAFE_FUNCS[fn_id]
                args = [_run(a) for a in node.args]
                if not all(isinstance(a, (int, float)) and not isinstance(a, bool) and math.isfinite(a) for a in args):
                    raise ValueError("Non-finite function argument")
                if fn_id == "pow" and len(args) >= 2 and abs(args[1]) > 500:
                    raise ValueError("Exponent out of bounds")
                res = float(fn(*args))
                if not math.isfinite(res):
                    raise ValueError("Non-finite result")
                return res
            raise ValueError("Invalid AST")

        try:
            v = _run(self._tree)
            if math.isnan(v) or math.isinf(v) or abs(v) > 1e12:
                return None
            return round(v, 8)
        except Exception:
            return None


def _ast_is_zero(n: ast.AST) -> bool:
    return isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and float(n.value) == 0.0


def _ast_is_one(n: ast.AST) -> bool:
    return isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and float(n.value) == 1.0


def _ast_contains_var(n: ast.AST, var: str) -> bool:
    return any(isinstance(sub, ast.Name) and sub.id == var for sub in ast.walk(n))


def _diff_ast(node: ast.AST, var: str) -> ast.AST:
    """Symbolic differentiation on SafeMathExpression ASTs (chain/product/quotient/elementary rules)."""
    if isinstance(node, ast.Expression):
        return _diff_ast(node.body, var)
    if isinstance(node, ast.Constant):
        return ast.Constant(0)
    if isinstance(node, ast.Name):
        return ast.Constant(1 if node.id == var else 0)
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.USub):
            return ast.UnaryOp(op=ast.USub(), operand=_diff_ast(node.operand, var))
        if isinstance(node.op, ast.UAdd):
            return _diff_ast(node.operand, var)
    if isinstance(node, ast.BinOp):
        u, v = node.left, node.right
        du, dv = _diff_ast(u, var), _diff_ast(v, var)
        if isinstance(node.op, ast.Add):
            return ast.BinOp(du, ast.Add(), dv)
        if isinstance(node.op, ast.Sub):
            return ast.BinOp(du, ast.Sub(), dv)
        if isinstance(node.op, ast.Mult):
            return ast.BinOp(
                ast.BinOp(du, ast.Mult(), v),
                ast.Add(),
                ast.BinOp(u, ast.Mult(), dv),
            )
        if isinstance(node.op, ast.Div):
            num = ast.BinOp(
                ast.BinOp(du, ast.Mult(), v),
                ast.Sub(),
                ast.BinOp(u, ast.Mult(), dv),
            )
            den = ast.BinOp(v, ast.Pow(), ast.Constant(2))
            return ast.BinOp(num, ast.Div(), den)
        if isinstance(node.op, ast.Pow):
            if not _ast_contains_var(v, var):
                new_exp = ast.Constant(v.value - 1) if isinstance(v, ast.Constant) and isinstance(v.value, (int, float)) else ast.BinOp(v, ast.Sub(), ast.Constant(1))
                return ast.BinOp(
                    ast.BinOp(v, ast.Mult(), ast.BinOp(u, ast.Pow(), new_exp)),
                    ast.Mult(),
                    du,
                )
            if not _ast_contains_var(u, var):
                return ast.BinOp(
                    ast.BinOp(node, ast.Mult(), ast.Call(func=ast.Name("log", ctx=ast.Load()), args=[u], keywords=[])),
                    ast.Mult(),
                    dv,
                )
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and len(node.args) == 1:
        fn = node.func.id
        u = node.args[0]
        du = _diff_ast(u, var)
        outer: ast.AST | None = None
        if fn == "sin":
            outer = ast.Call(ast.Name("cos", ctx=ast.Load()), [u], [])
        elif fn == "cos":
            outer = ast.UnaryOp(ast.USub(), ast.Call(ast.Name("sin", ctx=ast.Load()), [u], []))
        elif fn == "tan":
            outer = ast.BinOp(
                ast.Constant(1),
                ast.Div(),
                ast.BinOp(ast.Call(ast.Name("cos", ctx=ast.Load()), [u], []), ast.Pow(), ast.Constant(2)),
            )
        elif fn == "exp":
            outer = ast.Call(ast.Name("exp", ctx=ast.Load()), [u], [])
        elif fn in ("log", "ln"):
            outer = ast.BinOp(ast.Constant(1), ast.Div(), u)
        elif fn == "sqrt":
            outer = ast.BinOp(ast.Constant(1), ast.Div(), ast.BinOp(ast.Constant(2), ast.Mult(), node))
        if outer is not None:
            return ast.BinOp(outer, ast.Mult(), du)
    raise ValueError("Unsupported symbolic node")


def _simplify_diff_ast(node: ast.AST) -> ast.AST:
    if isinstance(node, ast.UnaryOp):
        inner = _simplify_diff_ast(node.operand)
        if isinstance(node.op, ast.UAdd):
            return inner
        if _ast_is_zero(inner):
            return ast.Constant(0)
        if isinstance(node.op, ast.USub) and isinstance(inner, ast.Constant) and isinstance(inner.value, (int, float)):
            return ast.Constant(-inner.value)
        return ast.UnaryOp(node.op, inner)
    if isinstance(node, ast.BinOp):
        l = _simplify_diff_ast(node.left)
        r = _simplify_diff_ast(node.right)
        if isinstance(l, ast.Constant) and isinstance(r, ast.Constant) and isinstance(l.value, (int, float)) and isinstance(r.value, (int, float)):
            try:
                if isinstance(node.op, ast.Add):
                    return ast.Constant(l.value + r.value)
                if isinstance(node.op, ast.Sub):
                    return ast.Constant(l.value - r.value)
                if isinstance(node.op, ast.Mult):
                    return ast.Constant(l.value * r.value)
            except Exception:
                pass
        if isinstance(node.op, ast.Add):
            if _ast_is_zero(l):
                return r
            if _ast_is_zero(r):
                return l
        elif isinstance(node.op, ast.Sub):
            if _ast_is_zero(r):
                return l
            if _ast_is_zero(l):
                return _simplify_diff_ast(ast.UnaryOp(ast.USub(), r))
        elif isinstance(node.op, ast.Mult):
            if _ast_is_zero(l) or _ast_is_zero(r):
                return ast.Constant(0)
            if _ast_is_one(l):
                return r
            if _ast_is_one(r):
                return l
        elif isinstance(node.op, ast.Div):
            if _ast_is_zero(l):
                return ast.Constant(0)
            if _ast_is_one(r):
                return l
        elif isinstance(node.op, ast.Pow):
            if _ast_is_zero(r):
                return ast.Constant(1)
            if _ast_is_one(r):
                return l
        return ast.BinOp(l, node.op, r)
    if isinstance(node, ast.Call):
        return ast.Call(node.func, [_simplify_diff_ast(a) for a in node.args], [])
    return node


def differentiate_math_expr(expr: str, variable: str = "x", constants: set[str] | None = None) -> str:
    """Compute a clean symbolic derivative expression string (with central-difference fallback)."""
    var = variable if re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,15}$", variable or "") else "x"
    sm = SafeMathExpression(expr, variable=var, extra_vars=constants)
    try:
        d_tree = _simplify_diff_ast(_diff_ast(sm._tree, var))
        out = ast.unparse(d_tree).replace("**", "^")
        # Normalize float constants ending in .0 when exact integer
        out = re.sub(r"\b(\d+)\.0\b", r"\1", out)
        SafeMathExpression(out, variable=var, extra_vars=constants)
        return out
    except Exception:
        prep = _preprocess_math_expr(expr, extra_vars=constants, variable=var)
        p_hi = re.sub(rf"\b{re.escape(var)}\b", f"({var}+0.0001)", prep)
        p_lo = re.sub(rf"\b{re.escape(var)}\b", f"({var}-0.0001)", prep)
        return f"(({p_hi}) - ({p_lo})) / 0.0002"


def sample_math_graph(
    expressions: list[dict[str, Any]],
    x_min: float = -6.283185,
    x_max: float = 6.283185,
    samples: int = 360,
    discrete: bool = False,
    variable: str = "x",
    constants: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Deterministically calculate plot series points from safe expressions (supports mixed discrete & continuous series)."""
    if not (math.isfinite(x_min) and math.isfinite(x_max)) or x_max <= x_min:
        raise ValueError("x_max must be greater than x_min")
    n_pts = max(8, min(int(samples), MAX_CHART_POINTS))
    compiled_series: list[dict[str, Any]] = []
    const_vals = {k: float(v) for k, v in (constants or {}).items()}
    extra_vars = set(const_vals.keys())

    start_i = int(math.ceil(x_min))
    end_i = int(math.floor(x_max))
    if end_i - start_i > MAX_CHART_POINTS:
        end_i = start_i + MAX_CHART_POINTS
    xs_discrete = [float(i) for i in range(start_i, end_i + 1)] or [float(x_min), float(x_max)]
    step = (x_max - x_min) / (n_pts - 1)
    xs_cont = [round(x_min + i * step, 6) for i in range(n_pts)]

    for item in expressions[:MAX_CHART_SERIES]:
        expr_str = str(item.get("expr") or "").strip()
        label = sanitize_plain_text(item.get("label") or expr_str, 80)
        s_discrete = bool(item["discrete"]) if "discrete" in item else bool(discrete)
        xs = xs_discrete if s_discrete else xs_cont
        compiled = SafeMathExpression(expr_str, extra_vars=extra_vars, variable=variable)
        points = []
        for x in xs:
            y = compiled.eval({**const_vals, variable: x}) if const_vals else compiled.eval_at(x)
            points.append({"x": x, "y": y})
        compiled_series.append({
            "label": label,
            "expr": expr_str,
            "discrete": s_discrete,
            "points": points,
        })

    return {
        "x_min": x_min,
        "x_max": x_max,
        "discrete": bool(discrete) or (bool(compiled_series) and all(s.get("discrete") for s in compiled_series)),
        "samples": max((len(s["points"]) for s in compiled_series), default=0),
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
    pulse_duty = 0.35
    target_pts: list[dict[str, float | None]] = []
    prev_val: float | None = None
    for x in xs:
        u = w * x
        if wf == "sawtooth":
            val = amp * (((u / math.pi + 1.0) % 2.0) - 1.0)
        elif wf == "triangle":
            val = amp * (2.0 / math.pi) * math.asin(math.sin(u))
        elif wf == "pulse":
            phase = ((u / (2.0 * math.pi) + 0.5) % 1.0) - 0.5
            val = amp if abs(phase) <= (pulse_duty / 2.0) else 0.0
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
            total = pulse_duty
            for k in range(1, n_terms + 1):
                total += (2.0 / (math.pi * k)) * math.sin(math.pi * k * pulse_duty) * math.cos(k * u)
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


_UNSUPPORTED_MERMAID_HEADERS = (
    "xychart",
    "pie",
    "gantt",
    "sequencediagram",
    "classdiagram",
    "erdiagram",
    "statediagram",
    "journey",
    "gitgraph",
    "mindmap",
    "quadrantchart",
    "timeline",
    "sankey",
    "requirementdiagram",
    "c4context",
    "c4container",
    "c4component",
    "block-beta",
    "packet-beta",
    "kanban",
    "architecture-beta",
)

_MERMAID_SKIP_DIRECTIVES = (
    "click ",
    "classdef ",
    "class ",
    "style ",
    "linkstyle ",
    "acctitle",
    "accdescr",
    "<script",
)


def _strip_mermaid_frontmatter_and_comments(src: str) -> list[str]:
    text = str(src or "").replace("\r\n", "\n").strip()
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            text = parts[2].strip()
    out: list[str] = []
    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("%%"):
            continue
        # Strip inline %% comments
        if "%%" in ln:
            ln = ln.split("%%", 1)[0].strip()
        if ln:
            out.append(ln)
    return out


def _split_mermaid_statements(line: str) -> list[str]:
    """Split semicolon-separated statements outside quotes/brackets."""
    parts: list[str] = []
    cur: list[str] = []
    quote = ""
    depth = 0
    for ch in line:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in ('"', "'"):
            quote = ch
            cur.append(ch)
        elif ch in "([{":
            depth += 1
            cur.append(ch)
        elif ch in ")]}":
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == ";" and depth == 0:
            seg = "".join(cur).strip()
            if seg:
                parts.append(seg)
            cur = []
        else:
            cur.append(ch)
    seg = "".join(cur).strip()
    if seg:
        parts.append(seg)
    return parts


def _clean_mermaid_label(raw: str) -> str:
    txt = str(raw or "").strip()
    if len(txt) >= 2 and ((txt[0] == '"' and txt[-1] == '"') or (txt[0] == "'" and txt[-1] == "'")):
        txt = txt[1:-1].strip()
    txt = re.sub(r"<br\s*/?>", "\n", txt, flags=re.IGNORECASE)
    return sanitize_plain_text(txt, 160)


def parse_mermaid_pie_spec(src: str) -> dict[str, Any] | None:
    """Parse Mermaid `pie` chart syntax into validated pie_chart data when strictly valid."""
    lines = _strip_mermaid_frontmatter_and_comments(src)
    if not lines:
        return None
    first = lines[0].lower()
    if not (first == "pie" or first.startswith("pie ")):
        return None
    title = "Distribution"
    m_inline_t = re.search(r"\btitle\s+(.+)$", lines[0], re.IGNORECASE)
    if m_inline_t:
        title = _clean_mermaid_label(m_inline_t.group(1))
    labels: list[str] = []
    values: list[float] = []
    for ln in lines[1:]:
        if ln.lower().startswith("title "):
            title = _clean_mermaid_label(ln[6:])
            continue
        m = re.match(r'^"([^"]+)"\s*:\s*(-?\d+(?:\.\d+)?)\s*$', ln) or re.match(r"^([^:]+?)\s*:\s*(-?\d+(?:\.\d+)?)\s*$", ln)
        if m:
            lbl = _clean_mermaid_label(m.group(1))
            try:
                val = float(m.group(2))
            except Exception:
                continue
            if lbl and math.isfinite(val) and val >= 0:
                labels.append(lbl[:60])
                values.append(val)
    if len(labels) < 2:
        return None
    return {"title": title, "labels": labels, "series": [{"name": title, "values": values}]}


def parse_mermaid_to_flowchart_spec(src: str) -> dict[str, Any] | None:
    """
    Safely parse Mermaid flowchart (`flowchart TD|LR` / `graph TD|LR`) syntax into structured
    nodes, edges, and subgraph groups while rejecting unsupported diagram types and preventing
    structural directives (`subgraph`, `end`, `direction`) from becoming diagram nodes.
    """
    lines = _strip_mermaid_frontmatter_and_comments(src)
    if not lines:
        return None
    first = lines[0].lower().rstrip(";")
    if any(first == h or first.startswith(h + " ") or first.startswith(h + "\t") for h in _UNSUPPORTED_MERMAID_HEADERS):
        return None
    if not (first == "flowchart" or first.startswith("flowchart ") or first == "graph" or first.startswith("graph ")):
        return None
    # Reject confused chart bodies inside graph/flowchart fences
    body_low = "\n".join(lines[1:]).lower()
    if re.search(r"^\s*(?:xychart-beta|x-axis|y-axis)\b", body_low, re.MULTILINE):
        return None

    dir_tokens = first.split()
    raw_dir = dir_tokens[1].upper() if len(dir_tokens) > 1 else "TD"
    direction = "LR" if raw_dir in ("LR", "RL") else "TD"

    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, str]] = []
    groups: list[dict[str, Any]] = []
    group_stack: list[dict[str, Any]] = []

    def _strip_class_suffix(tok: str) -> str:
        return re.sub(r":::[A-Za-z0-9_-]+$", "", tok.strip()).strip()

    def _register_node(raw_tok: str) -> str:
        tok = _strip_class_suffix(raw_tok)
        if not tok:
            return ""
        # Match ID with stadium ([..]), double-circle ((..)), subroutine [[..]], db [(..)],
        # hexagon {{..}}, diamond {..}, rounded (..), or rect [..]
        patterns = [
            (r"^([A-Za-z0-9_-]+)\s*\(\[(.+?)\]\)$", "pill"),
            (r"^([A-Za-z0-9_-]+)\s*\(\((.+?)\)\)$", "pill"),
            (r"^([A-Za-z0-9_-]+)\s*\{\{(.+?)\}\}$", "diamond"),
            (r"^([A-Za-z0-9_-]+)\s*\{(.+?)\}$", "diamond"),
            (r"^([A-Za-z0-9_-]+)\s*\[\[(.+?)\]\]$", "rect"),
            (r"^([A-Za-z0-9_-]+)\s*\[\((.+?)\)\]$", "rounded"),
            (r"^([A-Za-z0-9_-]+)\s*\[(.+?)\]$", "rect"),
            (r"^([A-Za-z0-9_-]+)\s*\((.+?)\)$", "rounded"),
            (r"^([A-Za-z0-9_-]+)$", "bare"),
        ]
        nid = ""
        lbl = ""
        shape = "rect"
        explicit_def = False
        for pat, shp in patterns:
            m = re.match(pat, tok)
            if m:
                nid = m.group(1)[:32]
                if shp == "bare":
                    lbl = nid
                    shape = "rect"
                else:
                    lbl = _clean_mermaid_label(m.group(2)) or nid
                    shape = shp
                    explicit_def = True
                break
        if not nid:
            nid = re.sub(r"[^A-Za-z0-9_-]", "_", tok)[:32] or f"n{len(nodes) + 1}"
            lbl = _clean_mermaid_label(tok) or nid
            shape = "rect"

        if nid not in nodes:
            nodes[nid] = {"id": nid, "label": lbl, "shape": shape}
        elif explicit_def:
            # Upgrade bare node reference when full label/shape definition appears later
            nodes[nid]["label"] = lbl
            nodes[nid]["shape"] = shape
        if group_stack:
            grp = group_stack[-1]
            if nid not in grp["node_ids"]:
                grp["node_ids"].append(nid)
        return nid

    # Match edges: -->|lbl|, -.->|lbl|, ==>|lbl|, -- lbl -->, -. lbl .->, == lbl ==>, -->, -.->, ==>, ---
    edge_sep_re = re.compile(
        r"\s*(?:"
        r"--+>\s*(?:\|([^|]+)\|\s*)?"
        r"|-\.+->\s*(?:\|([^|]+)\|\s*)?"
        r"|==+>\s*(?:\|([^|]+)\|\s*)?"
        r"|--\s+([^-\n]+?)\s+--+>"
        r"|-\.\s+([^.\n]+?)\s+\.-+>"
        r"|==\s+([^=\n]+?)\s+==+>"
        r"|---\s*"
        r")\s*"
    )

    def _split_parallel_endpoints(chunk: str) -> list[str]:
        parts: list[str] = []
        cur: list[str] = []
        quote = ""
        depth = 0
        for ch in chunk:
            if quote:
                cur.append(ch)
                if ch == quote:
                    quote = ""
            elif ch in ('"', "'"):
                quote = ch
                cur.append(ch)
            elif ch in "([{":
                depth += 1
                cur.append(ch)
            elif ch in ")]}":
                depth = max(0, depth - 1)
                cur.append(ch)
            elif ch == "&" and depth == 0:
                p = "".join(cur).strip()
                if p:
                    parts.append(p)
                cur = []
            else:
                cur.append(ch)
        p = "".join(cur).strip()
        if p:
            parts.append(p)
        return parts

    def _split_edge_chain(stmt: str) -> tuple[list[str], list[str]]:
        """Split 'A -->|x| B --> C' respecting quotes and node brackets."""
        segments: list[str] = []
        labels: list[str] = []
        pos = 0
        quote = ""
        depth = 0
        i = 0
        while i < len(stmt):
            ch = stmt[i]
            if quote:
                if ch == quote:
                    quote = ""
                i += 1
                continue
            if ch in ('"', "'"):
                quote = ch
                i += 1
                continue
            if ch in "([{":
                depth += 1
                i += 1
                continue
            if ch in ")]}":
                depth = max(0, depth - 1)
                i += 1
                continue
            if depth == 0:
                m = edge_sep_re.match(stmt, i)
                if m:
                    segments.append(stmt[pos:i].strip())
                    elbl = next((g for g in m.groups() if g is not None), "")
                    labels.append(_clean_mermaid_label(elbl)[:64])
                    i = m.end()
                    pos = i
                    continue
            i += 1
        segments.append(stmt[pos:].strip())
        return segments, labels

    for raw_ln in lines[1:]:
        for ln in _split_mermaid_statements(raw_ln):
            low = ln.lower()
            if not ln or low.startswith(_MERMAID_SKIP_DIRECTIVES):
                continue
            if re.match(r"^direction\s+(?:tb|td|bt|rl|lr)\s*$", low):
                continue
            if low == "end":
                if group_stack:
                    finished = group_stack.pop()
                    if finished["node_ids"]:
                        groups.append(finished)
                continue
            m_sub = re.match(r"^subgraph\s+(.+)$", ln, re.IGNORECASE)
            if m_sub:
                sub_raw = m_sub.group(1).strip()
                m_sub_id = re.match(r"^([A-Za-z0-9_-]+)\s*\[(.+?)\]$", sub_raw)
                if m_sub_id:
                    gid = m_sub_id.group(1)[:32]
                    glabel = _clean_mermaid_label(m_sub_id.group(2)) or gid
                else:
                    glabel = _clean_mermaid_label(sub_raw) or f"Group {len(groups) + len(group_stack) + 1}"
                    gid = re.sub(r"[^A-Za-z0-9_-]", "_", glabel)[:32] or f"g{len(groups) + 1}"
                group_stack.append({"id": gid, "label": glabel, "node_ids": []})
                continue

            segs, lbls = _split_edge_chain(ln)
            if len(segs) >= 2 and all(segs):
                for idx_seg in range(len(segs) - 1):
                    src_toks = _split_parallel_endpoints(segs[idx_seg])
                    dst_toks = _split_parallel_endpoints(segs[idx_seg + 1])
                    elbl = lbls[idx_seg]
                    for st in src_toks:
                        sid = _register_node(st)
                        for dt in dst_toks:
                            did = _register_node(dt)
                            if sid and did:
                                edges.append({"from": sid, "to": did, "label": elbl})
            elif any(ch in ln for ch in "[{(") or re.match(r"^[A-Za-z0-9_-]+(?:::\S+)?$", ln):
                _register_node(ln)

    while group_stack:
        finished = group_stack.pop()
        if finished["node_ids"]:
            groups.append(finished)

    if not nodes:
        return None
    out: dict[str, Any] = {"direction": direction, "nodes": list(nodes.values()), "edges": edges}
    if groups:
        out["groups"] = groups
    return out


def _validate_function_explorer_data(data: dict[str, Any], title: str) -> tuple[bool, dict[str, Any], str]:
    """Validate and normalize a parameterized interactive mathematical function explorer payload."""
    var_in = data.get("variable")
    if isinstance(var_in, dict):
        var_raw = str(var_in.get("name") or var_in.get("id") or "x").strip()
        var_unit_fallback = sanitize_plain_text(var_in.get("unit") or "", 24)
        var_label_fallback = sanitize_plain_text(var_in.get("label") or var_raw, 40)
    else:
        var_raw = str(var_in or "x").strip()
        var_unit_fallback = ""
        var_label_fallback = var_raw
    try:
        variable = _validate_param_name(var_raw or "x")
    except ValueError as e:
        return False, {}, f"Invalid function_explorer independent variable: {e}"

    dom_in = data.get("domain") if isinstance(data.get("domain"), dict) else {}
    try:
        dmin = float(dom_in.get("min") if dom_in.get("min") is not None else data.get("x_min", -10.0))
        dmax = float(dom_in.get("max") if dom_in.get("max") is not None else data.get("x_max", 10.0))
    except Exception:
        return False, {}, "function_explorer domain bounds must be numeric."
    if not (math.isfinite(dmin) and math.isfinite(dmax)) or dmax <= dmin or dmin < -1_000_000_000 or dmax > 1_000_000_000:
        return False, {}, "function_explorer domain must satisfy -1e9 <= min < max <= 1e9."

    raw_sc = data.get("sample_count") if data.get("sample_count") is not None else data.get("samples", 240)
    try:
        sc = int(raw_sc)
    except Exception:
        return False, {}, "function_explorer sample_count must be an integer."
    if sc < 10 or sc > MAX_CHART_POINTS:
        return False, {}, f"function_explorer sample_count must be between 10 and {MAX_CHART_POINTS}."

    # Parse optional physical/domain constants: {"R": 8.314} or {"R": {"value": 8.314, "unit": "..."}}
    raw_consts = data.get("constants") if isinstance(data.get("constants"), dict) else {}
    clean_constants: dict[str, dict[str, Any]] = {}
    const_values: dict[str, float] = {}
    for k, v in list(raw_consts.items())[:8]:
        k_str = str(k or "").strip()
        if isinstance(v, dict):
            val_raw = v.get("value")
            unit_raw = sanitize_plain_text(v.get("unit") or "", 24)
            lbl_raw = sanitize_plain_text(v.get("label") or k_str, 40)
        else:
            val_raw = v
            unit_raw = ""
            lbl_raw = k_str
        if k_str in _SAFE_CONSTS:
            try:
                fval_builtin = float(val_raw)
                if math.isfinite(fval_builtin) and abs(fval_builtin - _SAFE_CONSTS[k_str]) <= 0.1:
                    clean_constants[k_str] = {"value": fval_builtin, "unit": unit_raw, "label": lbl_raw}
                    continue
            except Exception:
                pass
        try:
            cid = _validate_param_name(k_str)
        except ValueError as e:
            return False, {}, f"Invalid constant name '{k}': {e}"
        if cid == variable:
            return False, {}, f"Constant '{cid}' cannot have the same name as independent variable '{variable}'."
        if isinstance(val_raw, bool) or not isinstance(val_raw, (int, float)) or not math.isfinite(float(val_raw)):
            return False, {}, f"Constant '{cid}' must have a finite numeric value."
        fval = float(val_raw)
        clean_constants[cid] = {"value": fval, "unit": unit_raw, "label": lbl_raw}
        const_values[cid] = fval

    raw_p = data.get("params") if isinstance(data.get("params"), dict) else {}
    raw_params_list = data.get("parameters") if isinstance(data.get("parameters"), list) else []
    clean_params_list: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for p in raw_params_list[:8]:
        if not isinstance(p, dict):
            continue
        try:
            pid = _validate_param_name(str(p.get("id") or p.get("name") or ""))
        except ValueError as e:
            return False, {}, str(e)
        if pid in seen_ids or pid == variable or pid in const_values:
            continue
        seen_ids.add(pid)
        try:
            pmin = float(p.get("min", -10.0))
            pmax = float(p.get("max", 10.0))
            if not (math.isfinite(pmin) and math.isfinite(pmax)) or pmax <= pmin:
                pmin, pmax = -10.0, 10.0
            pdef = float(raw_p.get(pid) if isinstance(raw_p.get(pid), (int, float)) else p.get("default", 1.0))
            if not math.isfinite(pdef):
                pdef = (pmin + pmax) / 2.0
            pdef = max(pmin, min(pmax, pdef))
            step = float(p.get("step") if p.get("step") is not None else round((pmax - pmin) / 40.0, 4) or 0.1)
            if not math.isfinite(step) or step <= 0:
                step = 0.1
        except Exception:
            return False, {}, f"Invalid numeric parameter bounds for '{pid}'."
        clean_params_list.append({
            "id": pid,
            "label": sanitize_plain_text(p.get("label") or pid, 48),
            "default": round(pdef, 6),
            "min": round(pmin, 6),
            "max": round(pmax, 6),
            "step": round(step, 6),
            "unit": sanitize_plain_text(p.get("unit") or "", 24),
        })

    if not clean_params_list and raw_p:
        for k, v in list(raw_p.items())[:8]:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            try:
                pid = _validate_param_name(k)
            except ValueError:
                continue
            if pid == variable or pid in seen_ids or pid in const_values:
                continue
            seen_ids.add(pid)
            fv = float(v)
            pmin = round(min(-5.0, fv - 5.0), 4)
            pmax = round(max(5.0, fv + 5.0), 4)
            clean_params_list.append({
                "id": pid,
                "label": sanitize_plain_text(pid, 48),
                "default": round(fv, 6),
                "min": pmin,
                "max": pmax,
                "step": 0.1 if abs(fv) <= 3.0 else 0.5,
                "unit": "",
            })

    param_defaults = {p["id"]: float(p["default"]) for p in clean_params_list}
    expr_list_in = data.get("expressions")
    clean_exprs: list[dict[str, str]] = []
    if isinstance(expr_list_in, list) and expr_list_in:
        for item in expr_list_in[:MAX_CHART_SERIES]:
            if isinstance(item, str) and item.strip():
                clean_exprs.append({"expr": item.strip(), "label": sanitize_plain_text(item.strip(), 80)})
            elif isinstance(item, dict) and str(item.get("expr") or "").strip():
                e_str = str(item["expr"]).strip()
                clean_exprs.append({"expr": e_str, "label": sanitize_plain_text(item.get("label") or e_str, 80)})
    primary_expr = str(data.get("expression") or raw_p.get("expression") or "").strip()
    if not clean_exprs and primary_expr:
        clean_exprs = [{"expr": primary_expr, "label": sanitize_plain_text(data.get("equation_label") or primary_expr, 80)}]
    if not clean_exprs:
        return False, {}, "function_explorer requires a valid mathematical expression."
    if not primary_expr:
        primary_expr = clean_exprs[0]["expr"]

    extra_vars = set(param_defaults.keys()) | set(const_values.keys())
    if extra_vars and not re.search(rf"\b{re.escape(variable)}\b", clean_exprs[0]["expr"]):
        return (
            False,
            {},
            f"Expression '{clean_exprs[0]['expr']}' does not reference x-axis variable '{variable}'. "
            f"Rewrite expression in terms of '{variable}' (never use the dependent y-axis symbol inside expression), "
            f"or set data.variable to the actual independent x-axis symbol in '{clean_exprs[0]['expr']}' and remove it from parameters.",
        )
    try:
        compiled = [SafeMathExpression(it["expr"], extra_vars=extra_vars, variable=variable) for it in clean_exprs]
    except Exception as e:
        return False, {}, f"Unsafe or invalid function expression: {e}"

    env_defaults = {**const_values, **param_defaults}
    probe_n = 25
    step_x = (dmax - dmin) / (probe_n - 1)
    for idx_expr, comp_expr in enumerate(compiled):
        valid_pts = 0
        for i in range(probe_n):
            yv = comp_expr.eval_at(dmin + i * step_x, env_defaults)
            if yv is not None:
                valid_pts += 1
        if valid_pts < 2:
            return (
                False,
                {},
                f"function_explorer expression[{idx_expr}] ('{clean_exprs[idx_expr]['expr']}') produced fewer than 2 finite coordinates in domain.",
            )

    # Validate optional derived_values formulas
    raw_derived = data.get("derived_values") if isinstance(data.get("derived_values"), list) else []
    clean_derived: list[dict[str, Any]] = []
    for dv in raw_derived[:6]:
        if not isinstance(dv, dict):
            continue
        dv_expr = str(dv.get("expr") or "").strip()
        if not dv_expr:
            continue
        try:
            SafeMathExpression(dv_expr, extra_vars=extra_vars, variable=variable)
        except Exception as e:
            return False, {}, f"Unsafe or invalid derived_values expression '{dv_expr}': {e}"
        dv_item: dict[str, Any] = {
            "label": sanitize_plain_text(dv.get("label") or dv_expr, 48),
            "expr": sanitize_plain_text(dv_expr, 200),
            "unit": sanitize_plain_text(dv.get("unit") or "", 24),
        }
        if isinstance(dv.get("at"), (int, float)) and not isinstance(dv.get("at"), bool) and math.isfinite(float(dv["at"])):
            dv_item["at"] = round(float(dv["at"]), 6)
        clean_derived.append(dv_item)

    # Validate optional selected_points highlights
    raw_sel = data.get("selected_points") if isinstance(data.get("selected_points"), list) else []
    clean_selected: list[dict[str, Any]] = []
    for sp in raw_sel[:6]:
        if not isinstance(sp, dict):
            continue
        xv_raw = sp.get("x") if sp.get("x") is not None else sp.get(variable)
        if isinstance(xv_raw, bool) or not isinstance(xv_raw, (int, float)) or not math.isfinite(float(xv_raw)):
            continue
        clean_selected.append({
            "label": sanitize_plain_text(sp.get("label") or f"{variable}={round(float(xv_raw), 4)}", 48),
            "x": round(float(xv_raw), 6),
        })

    # Optional assumptions list
    raw_assump = data.get("assumptions") if isinstance(data.get("assumptions"), list) else []
    clean_assumptions = [sanitize_plain_text(a, 140) for a in raw_assump[:6] if str(a).strip()]

    analysis = str(data.get("analysis") or "").strip().lower()
    if analysis not in ("quadratic", "general"):
        expr_low = primary_expr.lower().replace(" ", "")
        is_quad = (
            variable == "x"
            and {"a", "b", "c"}.issubset(set(param_defaults.keys()))
            and ("x^2" in expr_low or "x**2" in expr_low)
        )
        analysis = "quadratic" if is_quad else "general"

    clean_data = {
        "widget_type": "function_explorer",
        "template": "function_explorer",
        "title": title or "Interactive Mathematical Function Explorer",
        "variable": variable,
        "expression": sanitize_plain_text(primary_expr, 200),
        "expressions": clean_exprs,
        "domain": {"min": round(dmin, 6), "max": round(dmax, 6)},
        "x_label": sanitize_plain_text(data.get("x_label") or var_label_fallback or variable, 48),
        "y_label": sanitize_plain_text(data.get("y_label") or f"f({variable})", 48),
        "x_unit": sanitize_plain_text(data.get("x_unit") or var_unit_fallback, 24),
        "y_unit": sanitize_plain_text(data.get("y_unit") or "", 24),
        "sample_count": sc,
        "discrete": bool(data.get("discrete", False)),
        "analysis": analysis,
        "parameters": clean_params_list,
        "params": param_defaults,
        "constants": clean_constants,
        "derived_values": clean_derived,
        "selected_points": clean_selected,
        "assumptions": clean_assumptions,
    }
    return True, clean_data, ""


def validate_visual_component(raw: Any) -> tuple[bool, dict[str, Any], str]:
    """
    Validate and sanitize a single ARIA Canvas component dict (version=1).
    Returns (ok, sanitized_component, error_reason).
    """
    if not isinstance(raw, dict):
        return False, {}, "Component must be a JSON object."

    ctype = normalize_component_type(raw.get("type"))
    if ctype not in ALLOWED_COMPONENT_TYPES:
        return False, {}, f"Unsupported component type: '{ctype}'"

    raw_data = raw.get("data")
    data: dict[str, Any] = dict(raw_data) if isinstance(raw_data, dict) else {}
    for _fallback_k in (
        "kind", "diagram_type", "nodes", "edges", "blocks", "concepts", "elements",
        "steps", "items", "values", "levels", "series", "expressions", "expression",
        "x_min", "x_max", "variable", "groups", "mermaid", "connections", "links",
    ):
        if _fallback_k not in data and _fallback_k in raw:
            data[_fallback_k] = raw[_fallback_k]

    title = sanitize_plain_text(raw.get("title") or data.get("title") or "", 120)

    if ctype == "math_graph":
        exprs = data.get("expressions")
        pre_series = data.get("series")
        try:
            x_min = float(data.get("x_min", -6.283185))
            x_max = float(data.get("x_max", 6.283185))
        except Exception:
            return False, {}, "math_graph x_min and x_max must be numeric."
        if not (math.isfinite(x_min) and math.isfinite(x_max)) or x_max <= x_min:
            return False, {}, f"math_graph requires finite domain with x_max > x_min (got [{x_min}, {x_max}])."
        discrete = bool(data.get("discrete", False))
        var_name = str(data.get("variable") or ("n" if discrete else "x")).strip() or "x"
        raw_consts = data.get("constants")
        const_map: dict[str, float] = {}
        if isinstance(raw_consts, dict):
            for ck, cv in list(raw_consts.items())[:12]:
                csym = str(ck or "").strip()
                if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,15}$", csym) or csym == var_name:
                    continue
                val_raw = cv.get("value") if isinstance(cv, dict) else cv
                try:
                    fval = float(val_raw)
                    if math.isfinite(fval):
                        const_map[csym] = fval
                except Exception:
                    return False, {}, f"math_graph constant '{csym}' must be numeric."

        if isinstance(exprs, list) and exprs:
            try:
                samples = int(data.get("samples", 320))
            except Exception:
                return False, {}, "math_graph samples must be an integer."
            try:
                sampled = sample_math_graph(
                    exprs,
                    x_min=x_min,
                    x_max=x_max,
                    samples=samples,
                    discrete=discrete,
                    variable=var_name,
                    constants=const_map,
                )
            except Exception as e:
                return False, {}, f"Unsafe or invalid math_graph expression: {e}"
            for s in sampled.get("series") or []:
                fin_count = sum(1 for pt in (s.get("points") or []) if pt.get("y") is not None)
                if fin_count < 2:
                    return False, {}, f"math_graph series '{s.get('label', '')}' produced fewer than 2 finite coordinates."
        elif isinstance(pre_series, list) and pre_series:
            clean_s: list[dict[str, Any]] = []
            for s in pre_series[:MAX_CHART_SERIES]:
                if not isinstance(s, dict):
                    continue
                pts = s.get("points") or []
                clean_pts = []
                for pt in pts[:MAX_CHART_POINTS]:
                    if isinstance(pt, dict) and "x" in pt:
                        try:
                            fx = float(pt["x"])
                            if not math.isfinite(fx):
                                return False, {}, "math_graph coordinates must be finite numbers (NaN/Inf rejected)."
                            yv = pt.get("y")
                            if yv is None:
                                fy = None
                            else:
                                fy = float(yv)
                                if not math.isfinite(fy):
                                    return False, {}, "math_graph coordinates must be finite numbers (NaN/Inf rejected)."
                        except Exception:
                            return False, {}, "math_graph series points must contain numeric x/y values."
                        clean_pts.append({"x": fx, "y": fy})
                if clean_pts:
                    s_obj: dict[str, Any] = {
                        "label": sanitize_plain_text(s.get("label") or "Series", 80),
                        "points": clean_pts,
                    }
                    if "discrete" in s:
                        s_obj["discrete"] = bool(s["discrete"])
                    if s.get("expr"):
                        s_obj["expr"] = sanitize_plain_text(s["expr"], 200)
                    clean_s.append(s_obj)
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
            "variable": var_name,
            "x_label": sanitize_plain_text(data.get("x_label") or ("n" if discrete else "x"), 40),
            "y_label": sanitize_plain_text(data.get("y_label") or "y", 40),
            "x_unit": sanitize_plain_text(data.get("x_unit") or "", 20),
            "y_unit": sanitize_plain_text(data.get("y_unit") or "", 20),
            "source_note": sanitize_plain_text(data.get("source_note") or "", 160),
            **({"constants": const_map} if const_map else {}),
            **sampled,
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": "math_graph", "title": clean_data["title"], "data": clean_data}, ""

    if ctype in ("line_chart", "bar_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"):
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
                try:
                    if isinstance(v, dict) and "x" in v and "y" in v:
                        fx, fy = float(v["x"]), float(v["y"])
                        if not (math.isfinite(fx) and math.isfinite(fy)):
                            return False, {}, f"{ctype} values must be finite numbers (NaN/Inf rejected)."
                        vals_clean.append({"x": fx, "y": fy})
                    elif v is None:
                        vals_clean.append(None)
                    elif isinstance(v, bool):
                        return False, {}, f"{ctype} values must be numeric, not boolean."
                    else:
                        fv = float(v)
                        if not math.isfinite(fv):
                            return False, {}, f"{ctype} values must be finite numbers (NaN/Inf rejected)."
                        vals_clean.append(fv)
                except Exception:
                    return False, {}, f"{ctype} contains non-numeric value."
            clean_series.append({"name": sanitize_plain_text(s.get("name") or "Series", 60), "values": vals_clean})
        if not clean_series:
            return False, {}, "No valid numerical chart series found."
        clean_data = {
            "title": title or sanitize_plain_text(data.get("title") or "Data Chart", 120),
            "x_label": sanitize_plain_text(data.get("x_label") or "", 40),
            "y_label": sanitize_plain_text(data.get("y_label") or "", 40),
            "unit": sanitize_plain_text(data.get("unit") or "", 24),
            "center_label": sanitize_plain_text(data.get("center_label") or "", 24),
            "illustrative": bool(data.get("illustrative", False)),
            "source_note": sanitize_plain_text(data.get("source_note") or "", 180),
            "labels": labels,
            "series": clean_series,
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": ctype, "title": clean_data["title"], "data": clean_data}, ""

    if ctype == "educational_diagram":
        kind = normalize_diagram_kind(data.get("kind") or data.get("diagram_type") or "process")
        raw_nodes = data.get("nodes") or data.get("blocks") or data.get("concepts") or data.get("elements") or data.get("states") or []
        raw_edges = data.get("edges") or data.get("connections") or data.get("links") or []
        if isinstance(raw_nodes, list) and len(raw_nodes) > MAX_DIAGRAM_NODES:
            return False, {}, (
                f"Diagram has {len(raw_nodes)} nodes (max {MAX_DIAGRAM_NODES}). "
                "Split into logically grouped sub-diagrams instead of dropping nodes."
            )
        if isinstance(raw_edges, list) and len(raw_edges) > MAX_DIAGRAM_EDGES:
            return False, {}, (
                f"Diagram has {len(raw_edges)} edges (max {MAX_DIAGRAM_EDGES}). "
                "Split into logically grouped sub-diagrams instead of dropping edges."
            )
        clean_nodes, clean_edges = coerce_diagram_nodes_and_edges(data, ctype="educational_diagram")
        hl_indices = []
        for idx in (data.get("highlighted_indices") or [])[:24]:
            try:
                hl_indices.append(int(idx))
            except Exception:
                pass
        clean_data = {
            "kind": kind,
            "title": title or kind.replace("_", " ").title(),
            "caption": sanitize_plain_text(data.get("caption") or "", 240),
            "items": [sanitize_plain_text(i, 100) for i in (data.get("items") or [])[:24]],
            "values": [
                float(v)
                for v in (data.get("values") or [])[:24]
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
            ] if all(
                not isinstance(v, (int, float)) or isinstance(v, bool) or math.isfinite(float(v))
                for v in (data.get("values") or [])[:24]
            ) and all(
                isinstance(v, (int, float)) and not isinstance(v, bool)
                for v in (data.get("values") or [])[:24]
            ) else [
                float(v)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
                else sanitize_plain_text("" if (isinstance(v, float) and not math.isfinite(v)) else v, 32)
                for v in (data.get("values") or [])[:24]
            ],
            "highlighted_indices": hl_indices,
            "nodes": clean_nodes,
            "edges": clean_edges,
            "levels": [
                {"label": sanitize_plain_text(lv.get("label"), 64), "detail": sanitize_plain_text(lv.get("detail"), 120)}
                for lv in (data.get("levels") or [])[:12]
                if isinstance(lv, dict)
            ],
            "highlight": sanitize_plain_text(data.get("highlight") or "", 64),
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": ctype, "title": clean_data["title"], "data": clean_data}, ""

    if ctype == "flowchart":
        nodes_in = data.get("nodes") or data.get("blocks") or data.get("steps") or data.get("concepts") or data.get("elements") or []
        edges_in = data.get("edges") or data.get("connections") or data.get("links") or []
        groups_in = data.get("groups") or []
        if isinstance(data.get("mermaid"), str) and not nodes_in:
            parsed = parse_mermaid_to_flowchart_spec(data["mermaid"])
            if not parsed:
                return False, {}, "Invalid, empty, or unsupported Mermaid flowchart definition."
            nodes_in = parsed["nodes"]
            edges_in = parsed["edges"]
            groups_in = parsed.get("groups") or []
            data["direction"] = parsed["direction"]
        if isinstance(nodes_in, list) and len(nodes_in) > MAX_DIAGRAM_NODES:
            return False, {}, (
                f"Flowchart has {len(nodes_in)} nodes (safe rendering budget is {MAX_DIAGRAM_NODES}). "
                "Create a high-level overview with logically grouped subflows instead of dropping steps."
            )
        if isinstance(edges_in, list) and len(edges_in) > MAX_DIAGRAM_EDGES:
            return False, {}, (
                f"Flowchart has {len(edges_in)} edges (safe rendering budget is {MAX_DIAGRAM_EDGES}). "
                "Split into logically grouped sections instead of dropping edges."
            )
        coerced_in = {**data, "nodes": nodes_in, "edges": edges_in}
        clean_nodes, clean_edges = coerce_diagram_nodes_and_edges(coerced_in, ctype="flowchart")
        if not clean_nodes:
            return False, {}, "Flowchart requires non-empty nodes."
        seen_ids = {str(n.get("id") or "") for n in clean_nodes}
        clean_groups = []
        if isinstance(groups_in, list):
            for idx_g, g in enumerate(groups_in[:12], 1):
                if not isinstance(g, dict):
                    continue
                raw_g_nodes = g.get("node_ids") if isinstance(g.get("node_ids"), list) else (g.get("nodes") or [])
                g_nodes = [sanitize_plain_text(nid, 32) for nid in raw_g_nodes if sanitize_plain_text(nid, 32) in seen_ids]
                if g_nodes:
                    clean_groups.append({
                        "id": sanitize_plain_text(g.get("id") or f"g{idx_g}", 32),
                        "label": sanitize_plain_text(g.get("label") or f"Group {idx_g}", 80),
                        "node_ids": g_nodes,
                        "nodes": g_nodes,
                    })
        clean_data = {
            "title": title or "Workflow Flowchart",
            "direction": "LR" if str(data.get("direction") or "TD").upper() == "LR" else "TD",
            "nodes": clean_nodes,
            "edges": clean_edges,
            **({"groups": clean_groups} if clean_groups else {}),
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": "flowchart", "title": clean_data["title"], "data": clean_data}, ""

    if ctype in ("interactive_calculator", "interactive_demo", "interactive_widget"):
        tpl = str(data.get("widget_type") or data.get("template") or "").strip().lower()
        if tpl not in ALLOWED_WIDGET_TEMPLATES:
            return False, {}, f"Interactive widget template '{tpl}' is not in the trusted ARIA widget registry."
        if tpl == "function_explorer":
            ok_fe, clean_fe, err_fe = _validate_function_explorer_data(data, title)
            if not ok_fe:
                return False, {}, err_fe
            return True, {
                "version": COMPONENT_SCHEMA_VERSION,
                "type": ctype,
                "title": clean_fe["title"],
                "data": clean_fe,
            }, ""
        clean_params = {}
        raw_p = data.get("params") or {}
        if isinstance(raw_p, dict):
            for k, v in list(raw_p.items())[:16]:
                sk = sanitize_plain_text(k, 40)
                if isinstance(v, bool):
                    clean_params[sk] = v
                elif isinstance(v, (int, float)):
                    if not math.isfinite(float(v)):
                        return False, {}, f"Widget parameter '{sk}' must be finite (NaN/Inf rejected)."
                    clean_params[sk] = v
                elif isinstance(v, list):
                    clean_list = []
                    for v_i in v[:20]:
                        if isinstance(v_i, (int, float)) and not isinstance(v_i, bool):
                            if not math.isfinite(float(v_i)):
                                return False, {}, f"Widget parameter '{sk}' contains non-finite number (NaN/Inf rejected)."
                            clean_list.append(v_i)
                        else:
                            clean_list.append(sanitize_plain_text(v_i, 24))
                    clean_params[sk] = clean_list
                else:
                    clean_params[sk] = sanitize_plain_text(v, 80)
        clean_data = {
            "widget_type": tpl,
            "template": tpl,
            "title": title or tpl.replace("_", " ").title(),
            "params": clean_params,
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": ctype, "title": clean_data["title"], "data": clean_data}, ""

    if ctype == "comparison":
        items_in = data.get("items") or []
        if not isinstance(items_in, list) or len(items_in) < 2:
            return False, {}, "comparison requires at least 2 items."
        clean_items: list[dict[str, Any]] = []
        for it in items_in[:MAX_COMPARISON_ITEMS]:
            if not isinstance(it, dict):
                continue
            attrs_raw = it.get("attributes") if isinstance(it.get("attributes"), dict) else {}
            clean_attrs = {
                sanitize_plain_text(k, 48): sanitize_plain_text(v, 180)
                for k, v in list(attrs_raw.items())[:12]
            }
            diag_opt = None
            if isinstance(it.get("diagram"), dict):
                ok_d, clean_d, _ = validate_visual_component({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "educational_diagram",
                    "title": it["diagram"].get("title") or it.get("title") or "",
                    "data": it["diagram"],
                })
                if ok_d:
                    diag_opt = clean_d.get("data")
            clean_items.append({
                "title": sanitize_plain_text(it.get("title") or "Option", 80),
                "badge": sanitize_plain_text(it.get("badge") or "", 40),
                "summary": sanitize_plain_text(it.get("summary") or it.get("description") or "", 300),
                "pros": [sanitize_plain_text(p, 160) for p in (it.get("pros") or [])[:8]],
                "cons": [sanitize_plain_text(c, 160) for c in (it.get("cons") or [])[:8]],
                "attributes": clean_attrs,
                "diagram": diag_opt,
            })
        if len(clean_items) < 2:
            return False, {}, "comparison requires at least 2 valid item objects."
        clean_data = {
            "title": title or "Side-by-Side Comparison",
            "subtitle": sanitize_plain_text(data.get("subtitle") or "", 180),
            "criteria": [sanitize_plain_text(c, 48) for c in (data.get("criteria") or [])[:12]],
            "items": clean_items,
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": "comparison", "title": clean_data["title"], "data": clean_data}, ""

    if ctype == "metric_summary":
        metrics_in = data.get("metrics") or []
        if not isinstance(metrics_in, list) or not metrics_in:
            return False, {}, "metric_summary requires a non-empty 'metrics' list."
        clean_metrics: list[dict[str, Any]] = []
        for m in metrics_in[:MAX_METRICS]:
            if not isinstance(m, dict):
                continue
            basis = str(m.get("basis") or data.get("basis") or "calculated").strip().lower()
            if basis not in ("measured", "calculated", "illustrative"):
                basis = "calculated"
            pct_val = None
            if m.get("percent") is not None:
                try:
                    raw_pct = float(m["percent"])
                    if not math.isfinite(raw_pct):
                        return False, {}, "metric_summary percent must be finite (NaN/Inf rejected)."
                    pct_val = max(0.0, min(100.0, raw_pct))
                except Exception:
                    pct_val = None
            clean_metrics.append({
                "label": sanitize_plain_text(m.get("label") or "Metric", 64),
                "value": sanitize_plain_text(m.get("value") if m.get("value") is not None else "", 40),
                "unit": sanitize_plain_text(m.get("unit") or "", 24),
                "delta": sanitize_plain_text(m.get("delta") or "", 32),
                "percent": pct_val,
                "basis": basis,
                "note": sanitize_plain_text(m.get("note") or "", 140),
            })
        if not clean_metrics:
            return False, {}, "metric_summary had no valid metric entries."
        clean_data = {
            "title": title or "Key Metrics & Analytical Summary",
            "subtitle": sanitize_plain_text(data.get("subtitle") or data.get("summary") or "", 240),
            "metrics": clean_metrics,
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": "metric_summary", "title": clean_data["title"], "data": clean_data}, ""

    if ctype == "timeline":
        steps_in = data.get("steps") or data.get("items") or []
        if not isinstance(steps_in, list) or not steps_in:
            return False, {}, "timeline requires non-empty 'steps' or 'items'."
        clean_steps = []
        for idx, st in enumerate(steps_in[:16], 1):
            if isinstance(st, str):
                clean_steps.append({"step": idx, "title": sanitize_plain_text(st, 80), "detail": "", "meta": ""})
            elif isinstance(st, dict):
                clean_steps.append({
                    "step": idx,
                    "title": sanitize_plain_text(st.get("title") or st.get("label") or f"Step {idx}", 80),
                    "detail": sanitize_plain_text(st.get("detail") or st.get("description") or "", 280),
                    "meta": sanitize_plain_text(st.get("meta") or st.get("time") or "", 40),
                })
        clean_data = {"title": title or "Timeline", "steps": clean_steps}
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": "timeline", "title": clean_data["title"], "data": clean_data}, ""

    if ctype == "quiz":
        qs_in = data.get("questions") or []
        if not isinstance(qs_in, list) or not qs_in:
            return False, {}, "quiz requires non-empty 'questions' array."
        clean_qs: list[dict[str, Any]] = []
        for idx, q in enumerate(qs_in[:MAX_QUIZ_QUESTIONS], 1):
            if not isinstance(q, dict):
                continue
            qtype = str(q.get("type") or "mcq").strip().lower()
            if qtype not in ("mcq", "tf", "short"):
                qtype = "mcq"
            opts = [sanitize_plain_text(o, 180) for o in (q.get("options") or [])[:6]]
            if qtype == "tf" and not opts:
                opts = ["True", "False"]
            c_idx = q.get("correct_index")
            c_ans = sanitize_plain_text(q.get("correct_answer") or q.get("answer") or "", 180)
            if qtype in ("mcq", "tf") and opts:
                if c_idx is None:
                    if c_ans:
                        low_opts = [o.lower() for o in opts]
                        if c_ans.lower() in low_opts:
                            c_idx = low_opts.index(c_ans.lower())
                        else:
                            return False, {}, f"quiz question {idx} correct_answer does not match any option."
                    else:
                        return False, {}, f"quiz question {idx} missing valid correct_index."
                if isinstance(c_idx, bool):
                    return False, {}, f"quiz question {idx} correct_index must be an integer."
                try:
                    c_idx_i = int(c_idx)
                    if isinstance(c_idx, float) and c_idx != float(c_idx_i):
                        return False, {}, f"quiz question {idx} correct_index must be an integer."
                except Exception:
                    return False, {}, f"quiz question {idx} correct_index must be an integer."
                if c_idx_i < 0 or c_idx_i >= len(opts):
                    return False, {}, f"quiz question {idx} correct_index {c_idx_i} out of range [0, {len(opts) - 1}]."
                c_ans = opts[c_idx_i]
            else:
                c_idx_i = None
                if not c_ans:
                    continue
            qtxt = sanitize_plain_text(q.get("question") or q.get("prompt") or "", 360)
            if not qtxt:
                continue
            clean_qs.append({
                "id": sanitize_plain_text(q.get("id") or f"q{idx}", 24),
                "type": qtype,
                "question": qtxt,
                "options": opts,
                "correct_index": c_idx_i,
                "correct_answer": c_ans,
                "explanation": sanitize_plain_text(q.get("explanation") or "", 360),
            })
        if not clean_qs:
            return False, {}, "quiz contained no valid questions."
        clean_data = {
            "title": title or "Interactive Knowledge Check",
            "topic": sanitize_plain_text(data.get("topic") or "", 80),
            "questions": clean_qs,
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": "quiz", "title": clean_data["title"], "data": clean_data}, ""

    if ctype == "flashcards":
        cards_in = data.get("cards") or []
        if not isinstance(cards_in, list) or not cards_in:
            return False, {}, "flashcards requires non-empty 'cards' array."
        clean_cards: list[dict[str, Any]] = []
        for idx, c in enumerate(cards_in[:MAX_FLASHCARDS], 1):
            if not isinstance(c, dict):
                continue
            front = sanitize_plain_text(c.get("front") or c.get("question") or c.get("term") or "", 280)
            back = sanitize_plain_text(c.get("back") or c.get("answer") or c.get("definition") or "", 450)
            if not front or not back:
                continue
            clean_cards.append({
                "id": sanitize_plain_text(c.get("id") or f"fc{idx}", 24),
                "front": front,
                "back": back,
                "hint": sanitize_plain_text(c.get("hint") or "", 140),
                "tag": sanitize_plain_text(c.get("tag") or "", 40),
            })
        if not clean_cards:
            return False, {}, "flashcards contained no valid front/back cards."
        clean_data = {
            "title": title or "Revision Flashcards",
            "topic": sanitize_plain_text(data.get("topic") or "", 80),
            "cards": clean_cards,
        }
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": "flashcards", "title": clean_data["title"], "data": clean_data}, ""

    if ctype == "image_gallery":
        imgs_in = data.get("images") or []
        if not isinstance(imgs_in, list) or not imgs_in:
            return False, {}, "image_gallery requires non-empty 'images' list."
        variant_raw = str(data.get("variant") or "local").strip().lower()
        variant = "web_context" if variant_raw == "web_context" else "local"
        clean_imgs: list[dict[str, Any]] = []
        for im in imgs_in[:12]:
            if not isinstance(im, dict):
                continue
            p = sanitize_plain_text(im.get("path") or im.get("local_path") or "", 400).strip()
            # Offline strict policy: reject remote HTTP/HTTPS URLs as image src; allow local filesystem paths only
            if not p or re.match(r"^(?:https?:|data:|javascript:)", p, re.IGNORECASE):
                continue
            item: dict[str, Any] = {
                "path": p,
                "name": sanitize_plain_text(im.get("name") or p.rsplit("\\", 1)[-1].rsplit("/", 1)[-1], 100),
                "caption": sanitize_plain_text(im.get("caption") or "", 200),
            }
            if variant == "web_context":
                src_u = str(im.get("source_url") or "").strip()
                if re.match(r"^https?://", src_u, re.IGNORECASE) and not re.search(r"[\s<>\"']", src_u):
                    item["source_url"] = src_u[:600]
                src_dom = sanitize_plain_text(im.get("source_domain") or "", 120).strip()
                if src_dom:
                    item["source_domain"] = src_dom
                src_title = sanitize_plain_text(im.get("source_title") or "", 160).strip()
                if src_title:
                    item["source_title"] = src_title
                fit_val = str(im.get("fit") or "cover").strip().lower()
                item["fit"] = "contain" if fit_val == "contain" else "cover"
                if isinstance(im.get("from_article"), bool):
                    item["from_article"] = im["from_article"]
                for dim_k in ("width", "height"):
                    try:
                        dim_v = int(im.get(dim_k) or 0)
                        if 0 < dim_v <= 10000:
                            item[dim_k] = dim_v
                    except (TypeError, ValueError):
                        pass
                try:
                    ar_v = float(im.get("aspect_ratio") or 0.0)
                    if 0.2 <= ar_v <= 5.0:
                        item["aspect_ratio"] = round(ar_v, 3)
                except (TypeError, ValueError):
                    pass
            clean_imgs.append(item)
        if not clean_imgs:
            return False, {}, "image_gallery requires valid local image paths (external URLs are blocked offline)."
        default_title = "Visuals from Web Sources" if variant == "web_context" else "Local Images"
        clean_data: dict[str, Any] = {
            "title": title or default_title,
            "images": clean_imgs,
        }
        if variant == "web_context":
            clean_data["variant"] = "web_context"
        return True, {"version": COMPONENT_SCHEMA_VERSION, "type": "image_gallery", "title": clean_data["title"], "data": clean_data}, ""

    # Fallback sanitized passthrough for text/table/task_result/artifact_card/markdown/code_block/math_formula
    return True, {
        "version": COMPONENT_SCHEMA_VERSION,
        "type": ctype,
        "title": title,
        "data": {k: (sanitize_plain_text(v, MAX_TEXT_LEN) if isinstance(v, str) else v) for k, v in data.items()},
    }, ""


def validate_response_blocks(raw_payload: Any) -> tuple[bool, list[dict[str, Any]], list[str]]:
    """
    Validate a declarative adaptive response batch (`{"version": 1, "blocks": [...]}`) or list of components.
    Maps shorthand `diagram_type` / `diagram` fields cleanly onto version=1 schemas.
    """
    blocks: list[Any]
    if isinstance(raw_payload, dict) and isinstance(raw_payload.get("blocks"), list):
        blocks = raw_payload["blocks"]
    elif isinstance(raw_payload, list):
        blocks = raw_payload
    elif isinstance(raw_payload, dict):
        blocks = [raw_payload]
    else:
        return False, [], ["Declarative block payload must be an object or array."]

    validated: list[dict[str, Any]] = []
    errors: list[str] = []
    for raw_b in blocks[:MAX_RESPONSE_BLOCKS]:
        if not isinstance(raw_b, dict):
            errors.append("Skipped non-object block.")
            continue
        norm = dict(raw_b)
        btype = str(norm.get("type") or "").strip().lower()
        # Support illustrative declarative block shorthands (Section 8)
        if btype == "diagram":
            norm["type"] = "educational_diagram"
        if "data" not in norm:
            data_fields = {k: v for k, v in norm.items() if k not in ("version", "type", "title")}
            norm = {"version": COMPONENT_SCHEMA_VERSION, "type": norm.get("type"), "title": norm.get("title", ""), "data": data_fields}
        ok, clean_c, err = validate_visual_component(norm)
        if ok:
            validated.append(clean_c)
        else:
            errors.append(err)
    return bool(validated), validated, errors

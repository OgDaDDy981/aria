"""
ARIA — Independent Verification Engine (v5.1)
Independently validates produced files, compiled binaries, file moves, active apps,
and browser navigation using real on-disk / OS inspection — never trusting model claims alone.
"""

from __future__ import annotations

import difflib
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.canvas_schema import (
    ALLOWED_WIDGET_TEMPLATES,
    SafeMathExpression,
    _SAFE_CONSTS,
    _SAFE_FUNCS,
    get_component_capabilities,
    get_component_visualization_families,
    normalize_component_type,
    validate_visual_component,
)
from core.content_validator import ContentValidator, sanitize_model_output
from core.contracts import DeliverableSpec, DeliverableType, OutcomeStatus, TaskContract, VisualizationFamily
from memory.database import db
from tools.window_patterns import find_window_by_pattern


_VISUAL_COMP_TYPE_MAP: dict[str, set[str]] = {
    DeliverableType.MATHEMATICAL_GRAPH: {"math_graph"},
    DeliverableType.DATA_CHART: {"bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"},
    DeliverableType.DIAGRAM: {"educational_diagram"},
    DeliverableType.FLOWCHART: {"flowchart"},
    DeliverableType.INTERACTIVE_WIDGET: {"interactive_calculator", "interactive_demo", "interactive_widget", "quiz", "flashcards"},
    DeliverableType.COMPARISON: {"comparison", "data_table"},
    DeliverableType.METRIC_SUMMARY: {"metric_summary"},
    DeliverableType.QUIZ: {"quiz"},
    DeliverableType.FLASHCARDS: {"flashcards"},
    DeliverableType.IMAGE_GALLERY: {"image_gallery"},
}

_WIDGET_FAMILY_TYPES = {"interactive_widget", "interactive_demo", "interactive_calculator"}

_SUBJECT_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "of", "in", "on", "at", "to", "for", "with", "by", "about", "as", "into",
    "from", "over", "between", "under", "through", "using", "via", "this", "that", "it", "stuff", "thing",
    "please", "can", "could", "would", "will", "you", "me", "my", "our", "show", "tell", "give", "make",
    "create", "build", "generate", "draw", "plot", "graph", "chart", "diagram", "flowchart", "visual",
    "visualize", "visualise", "visualization", "visualisation", "illustrate", "illustration", "relevant",
    "explain", "explanation", "understand", "concept", "example", "sample", "interactive", "interactively",
    "slider", "sliders", "explorer", "widget", "curve", "data", "dataset", "values", "bar", "line", "pie",
    "donut", "scatter", "histogram", "comparing", "compare", "comparison", "showing", "representing", "how",
    "what", "why", "does", "work", "works", "simple", "easy", "concise", "brief", "briefly", "chat",
})

_NOTATION_EQUIVS: dict[str, tuple[str, ...]] = {
    "normal": ("normpdf", "gaussian", "bell", "sigma", "mu", "density"),
    "gaussian": ("normpdf", "normal", "bell", "sigma", "mu"),
    "bell": ("normpdf", "normal", "gaussian"),
    "parabola": ("x^2", "x**2", "quadratic", "vertex"),
    "quadratic": ("x^2", "x**2", "parabola"),
    "exponential": ("exp(", "e^", "growth", "decay"),
    "logarithm": ("log(", "ln("),
    "logarithmic": ("log(", "ln("),
    "boyle": ("pressure", "volume", "k/v", "n*r*t/v"),
    "ideal": ("gas", "n*r*t", "p*v", "pressure", "volume", "temperature"),
    "cooling": ("exp(", "temp", "ambient", "newton"),
    "entropy": ("log(", "prob", "shannon", "p*log"),
    "logistic": ("exp(", "1+exp", "carrying", "sigmoid"),
    "sigmoid": ("1/(1+exp", "logistic"),
    "harmonic": ("sin(", "cos(", "exp(", "oscill", "damped", "frequency"),
    "oscillation": ("sin(", "cos(", "wave", "harmonic", "period"),
    "fourier": ("fourier", "harmonic", "sin(", "cos("),
}


def _collect_component_corpus(comp: dict[str, Any]) -> str:
    data = comp.get("data") if isinstance(comp.get("data"), dict) else {}
    parts: list[str] = [str(comp.get("title") or ""), str(data.get("title") or "")]
    for key in ("x_label", "y_label", "x_unit", "y_unit", "unit", "caption", "source_note", "expression", "subtitle", "topic", "kind", "widget_type", "template"):
        if data.get(key):
            parts.append(str(data[key]))
    for lbl in (data.get("labels") or []):
        parts.append(str(lbl))
    for item in (data.get("items") or []):
        if isinstance(item, dict):
            parts.append(str(item.get("title") or ""))
            parts.append(str(item.get("summary") or ""))
        else:
            parts.append(str(item))
    for s in (data.get("series") or []):
        if isinstance(s, dict):
            parts.append(str(s.get("label") or s.get("name") or ""))
            parts.append(str(s.get("expr") or ""))
    for ex in (data.get("expressions") or []):
        if isinstance(ex, dict):
            parts.append(str(ex.get("expr") or ""))
            parts.append(str(ex.get("label") or ""))
        else:
            parts.append(str(ex))
    for n in (data.get("nodes") or []):
        if isinstance(n, dict):
            parts.append(str(n.get("label") or ""))
            parts.append(str(n.get("detail") or ""))
    for a in (data.get("assumptions") or []):
        parts.append(str(a))
    for m in (data.get("metrics") or []):
        if isinstance(m, dict):
            parts.append(str(m.get("label") or ""))
    for st in (data.get("steps") or []):
        if isinstance(st, dict):
            parts.append(str(st.get("title") or ""))
    return " ".join(parts).lower()


def _is_finite_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _http_status_ok(d: dict[str, Any]) -> bool:
    raw_st = d.get("status")
    if raw_st is None or raw_st == "":
        return True
    try:
        st = int(raw_st)
    except Exception:
        return False
    return 100 <= st < 400


def _extract_numeric_series_values(comp: dict[str, Any]) -> list[float]:
    data = comp.get("data") if isinstance(comp.get("data"), dict) else {}
    vals: list[float] = []
    for s in (data.get("series") or []):
        if not isinstance(s, dict):
            continue
        for v in (s.get("values") or []):
            if _is_finite_num(v):
                vals.append(float(v))
    return vals


def _extract_scatter_points(comp: dict[str, Any]) -> list[tuple[float, float]]:
    data = comp.get("data") if isinstance(comp.get("data"), dict) else {}
    pts: list[tuple[float, float]] = []
    for s in (data.get("series") or []):
        if not isinstance(s, dict):
            continue
        for v in (s.get("values") or s.get("points") or []):
            if isinstance(v, dict) and "x" in v and v.get("y") is not None:
                try:
                    fx, fy = float(v["x"]), float(v["y"])
                    if math.isfinite(fx) and math.isfinite(fy):
                        pts.append((fx, fy))
                except Exception:
                    pass
    return pts


def verify_visual_contract_alignment(
    comp: dict[str, Any],
    dv: DeliverableSpec | None = None,
    contract: TaskContract | None = None,
    final_output: str = "",
) -> tuple[bool, str]:
    """
    Deterministic semantic alignment & data fidelity check binding a validated Canvas component
    to the active TaskContract / DeliverableSpec without calling an LLM.
    """
    if not _component_has_valid_payload(comp):
        return False, "Component failed structural schema/payload validation."

    ctype = normalize_component_type(comp.get("type"))
    data = comp.get("data") if isinstance(comp.get("data"), dict) else {}
    caps = get_component_capabilities(comp)
    families = get_component_visualization_families(comp)

    exact_req = (dv.exact_component_type if dv else "") or ((contract.visualization or {}).get("exact_component_type") if contract else "")
    family_req = (dv.visualization_family if dv else "") or ((contract.visualization or {}).get("family") if contract else "")
    subj_req = (dv.subject if dv and dv.subject else "") or ((contract.visualization or {}).get("subject") if contract else "") or (contract.topic if contract else "")
    provenance = (dv.source_provenance if dv else "") or ((contract.visualization or {}).get("source_provenance") if contract else "")
    eq_or_data = (dv.equation_or_dataset if dv and dv.equation_or_dataset != "" else "") or ((contract.visualization or {}).get("equation_or_dataset") if contract else "")
    req_lu = (dv.required_labels_units if dv and isinstance(dv.required_labels_units, dict) else {}) or (
        (contract.visualization or {}).get("required_labels_units") if contract and isinstance((contract.visualization or {}).get("required_labels_units"), dict) else {}
    )

    # 1. Exact requested component type enforcement
    if exact_req:
        norm_exact = normalize_component_type(exact_req)
        if norm_exact in _WIDGET_FAMILY_TYPES:
            if ctype not in _WIDGET_FAMILY_TYPES:
                return False, f"Requested interactive widget, got '{ctype}'."
        elif ctype != norm_exact:
            return False, f"Requested exact component '{norm_exact}', got '{ctype}'."

    # 2. Deliverable type capability enforcement
    if dv is not None:
        is_open_illustration = (dv.type == DeliverableType.DIAGRAM and not exact_req and not family_req)
        if not is_open_illustration:
            allowed_types = _VISUAL_COMP_TYPE_MAP.get(dv.type, set())
            if (dv.type not in caps) and (ctype not in allowed_types):
                return False, f"Component '{ctype}' does not satisfy required deliverable '{dv.type}'."

    # 3. Visualization family enforcement
    if family_req:
        if family_req not in families:
            return False, f"Component '{ctype}' (families={sorted(families)}) does not match visualization family '{family_req}'."

    raw_cmd_low = (contract.raw_command if contract else "").lower()
    cmd_low = f"{raw_cmd_low} {subj_req}".lower()
    explicit_flow_intent = (
        normalize_component_type(exact_req) == "flowchart"
        or family_req == VisualizationFamily.PROCESS_FLOWCHART
        or (dv is not None and dv.type == DeliverableType.FLOWCHART)
        or bool(re.search(r"\b(?:flow\s*chart|process\s+flow|procedure|algorithm|steps\s+to\s+(?:calculate|compute|derive|find)|workflow|decision\s+tree)\b", cmd_low))
    )
    if ctype == "flowchart" and not explicit_flow_intent and re.search(
        r"\b(?:probability\s+distribution|probability\s+density|bell\s+curve|normal\s+distribution|gaussian|\bpdf\b|\bcdf\b|"
        r"derivative|integral|plot\s+(?:of|its)|graph\s+of\s+[a-z0-9(\\]|fourier\s+series|sine\s+wave|cosine\s+wave|polynomial\s+curve)\b",
        cmd_low,
    ):
        return False, "A flowchart cannot satisfy a mathematical plot, distribution curve, or waveform visualization request."

    # 3b. Discrete vs Continuous mathematical distribution, PMF vs CDF, and mixed comparison invariants
    is_discrete_dist_req = bool(re.search(
        r"\b(?:poisson|binomial|geometric|hypergeometric|bernoulli|negative\s+binomial|probability\s+mass\s+function|\bpmf\b|discrete\s+(?:probability|distribution|cdf))\b",
        cmd_low,
    ))
    is_cdf_req = bool(re.search(r"\b(?:cdf|cumulative\s+distribution)\b", cmd_low))
    is_pmf_or_pdf_req = bool(re.search(r"\b(?:pmf|pdf|probability\s+(?:mass|density))\b", cmd_low))
    is_continuous_dist_req = bool(re.search(
        r"\b(?:normal\s+distribution|gaussian|bell\s+curve|standard\s+normal|student'?s?\s+t|chi[\s\-]?square|exponential\s+distribution|\bpdf\b|\bcdf\b|continuous\s+(?:probability|density))\b",
        cmd_low,
    )) and not is_discrete_dist_req

    allows_normal_cmp = bool(re.search(r"\b(?:normal|gaussian)\b", raw_cmd_low))
    other_named_dist = bool(re.search(
        r"\b(?:poisson|binomial|geometric|hypergeometric|bernoulli|exponential|weibull|beta|gamma|chi[\s\-]?square|student'?s?\s+t|uniform|logistic)\b",
        cmd_low,
    ))

    if ctype in ("math_graph", "interactive_widget", "interactive_demo"):
        expr_blob = " ".join(
            [str(data.get("expression") or "")]
            + [str(e.get("expr") if isinstance(e, dict) else e) for e in (data.get("expressions") or [])]
            + [str(s.get("expr") or "") for s in (data.get("series") or []) if isinstance(s, dict)]
        ).lower()

        if (is_discrete_dist_req or (other_named_dist and not allows_normal_cmp)) and re.search(r"\b(?:normpdf|normal_pdf|normcdf|normal_cdf)\b", expr_blob):
            if not allows_normal_cmp:
                extra_req = " Discrete distributions must use discrete=True with exact PMF/CDF functions." if is_discrete_dist_req else ""
                return False, f"Gaussian distribution substituted for requested non-Normal probability distribution.{extra_req}"

        if ctype in ("interactive_widget", "interactive_demo") and is_discrete_dist_req and not bool(data.get("discrete", False)):
            return False, (
                f"Discrete distribution ('{subj_req}') must render with discrete=True stem points "
                "rather than a continuous smooth curve."
            )

        if (dv and dv.interactivity_required) and ctype in ("interactive_widget", "interactive_demo"):
            if (
                str(data.get("widget_type") or data.get("template") or "").lower() == "function_explorer"
                and not (data.get("parameters") or [])
                and (bool(data.get("constants")) or not (data.get("series") or data.get("expression")))
            ):
                return False, "Interactive explorer requested, but no interactive parameter sliders were configured."

        if ctype == "math_graph":
            series_list = [s for s in (data.get("series") or []) if isinstance(s, dict)]
            has_any_discrete = bool(data.get("discrete", False)) or any(bool(s.get("discrete", False)) for s in series_list)
            if is_discrete_dist_req and not has_any_discrete:
                return False, (
                    f"Discrete distribution ('{subj_req}') must render with discrete=True stem points "
                    "rather than a continuous smooth curve."
                )

            all_y_vals: list[float] = []
            for s in series_list:
                s_expr = str(s.get("expr") or "").lower()
                s_lbl = str(s.get("label") or "").lower()
                s_meta = f"{s_expr} {s_lbl}"
                s_discrete = bool(s["discrete"]) if "discrete" in s else bool(data.get("discrete", False))
                s_is_cdf = bool(re.search(r"(?:_cdf\b|\bnormcdf\b|\bcdf\b|cumulative)", s_meta)) or (
                    is_cdf_req and not bool(re.search(r"(?:_pmf|_pdf|\bpmf\b|\bpdf\b|density|mass)", s_meta))
                )
                s_is_pmf = s_discrete and (not s_is_cdf) and (
                    is_discrete_dist_req or bool(re.search(r"(?:_pmf|\bpmf\b|probability\s+mass)", s_meta))
                )
                s_is_pdf = (not s_discrete) and (not s_is_cdf) and (
                    is_continuous_dist_req or bool(re.search(r"(?:_pdf|\bnormpdf\b|\bpdf\b|density)", s_meta))
                )

                pts = s.get("points") or []
                mass_sum = 0.0
                prev_y: float | None = None
                for pt in pts:
                    if not isinstance(pt, dict) or pt.get("y") is None:
                        continue
                    px = float(pt.get("x", 0.0))
                    py = float(pt["y"])
                    all_y_vals.append(py)

                    if s_discrete and (s_is_pmf or s_is_cdf):
                        if abs(px - round(px)) > 1e-3:
                            return False, f"Discrete distribution sample x={px} must be integer-aligned."
                    if s_is_pmf or s_is_cdf:
                        if py < -1e-6 or py > 1.0 + 1e-6:
                            return False, f"Probability/CDF value at x={px:g} ({py}) out of valid [0, 1] bounds."
                    if s_is_cdf:
                        if prev_y is not None and py < prev_y - 1e-4:
                            return False, f"Cumulative distribution must be nondecreasing (dropped from {prev_y:.4f} to {py:.4f})."
                    elif s_is_pmf:
                        mass_sum += py
                    elif s_is_pdf:
                        if py < -1e-6:
                            return False, f"Continuous probability density cannot be negative ({py})."
                    prev_y = py

                if s_is_pmf and mass_sum > 1.02:
                    return False, f"Discrete PMF probability sum ({mass_sum:.3f}) exceeds 1.0."

            # Anti-constant-function substitution check unless user explicitly asked for a constant
            is_const_req = bool(re.search(r"\bconstant\s+function\b|y\s*=\s*-?\d+(?:\.\d+)?\s*$", cmd_low))
            if not is_const_req and len(all_y_vals) >= 2 and (max(all_y_vals) - min(all_y_vals)) <= 1e-8:
                return False, "Constant flat line substituted for a varying mathematical relationship."

        # Function explorer constant/variable dependence check
        if ctype in ("interactive_widget", "interactive_demo") and str(data.get("widget_type") or data.get("template") or "").lower() == "function_explorer":
            var_sym_fe = str(data.get("variable") or "x").strip() or "x"
            fe_expr = str(data.get("expression") or "").strip()
            is_const_req = bool(re.search(r"\bconstant\s+function\b|y\s*=\s*-?\d+(?:\.\d+)?\s*$", cmd_low))
            if fe_expr and not is_const_req and not re.search(rf"\b{re.escape(var_sym_fe)}\b", fe_expr):
                return False, f"Interactive expression '{fe_expr}' does not depend on independent variable '{var_sym_fe}'."

    # 4. Exact dataset fidelity (category-to-value mapping, ordering, duplicates, missing None, units, series, scatter pairs)
    if provenance in ("user_supplied", "attached_file") and isinstance(eq_or_data, dict):
        exp_labels = [str(x).strip() for x in (eq_or_data.get("labels") or []) if str(x).strip()]
        exp_vals: list[float | None] = [
            (None if v is None else float(v))
            for v in (eq_or_data.get("values") or [])
            if v is None or _is_finite_num(v)
        ]
        exp_pts = eq_or_data.get("points") or []
        exp_series = eq_or_data.get("series") or []
        exp_unit = str(
            eq_or_data.get("unit")
            or (req_lu.get("unit") if isinstance(req_lu, dict) else "")
            or ""
        ).strip()
        got_series = [s for s in (data.get("series") or []) if isinstance(s, dict)]

        if exp_unit:
            unit_corpus = " ".join([
                str(data.get("unit") or ""),
                str(data.get("y_unit") or ""),
                str(data.get("x_unit") or ""),
                str(data.get("y_label") or ""),
                str(data.get("title") or ""),
                str(comp.get("title") or ""),
                " ".join(str(s.get("name") or "") for s in got_series),
            ]).lower()
            if exp_unit.lower() not in unit_corpus:
                return False, f"Expected unit '{exp_unit}' missing from {ctype}."

        if exp_labels and exp_vals and len(exp_labels) == len(exp_vals):
            got_labels = [str(l).strip() for l in (data.get("labels") or [])]
            if not got_series:
                return False, f"Chart '{ctype}' contains no numerical data series."
            got_vals_primary: list[float | None] = [
                (None if v is None else float(v))
                for v in (got_series[0].get("values") or [])
                if v is None or _is_finite_num(v)
            ]
            if len(got_labels) != len(exp_labels) or len(got_vals_primary) != len(exp_vals):
                return False, (
                    f"Dataset cardinality mismatch in {ctype}: expected {len(exp_labels)} categories/values, "
                    f"got {len(got_labels)} labels and {len(got_vals_primary)} values."
                )
            def _label_matches(expected_lbl: str, got_lbl: str) -> bool:
                el_n = re.sub(r"\s+", " ", str(expected_lbl or "").strip()).lower()
                gl_n = re.sub(r"\s+", " ", str(got_lbl or "").strip()).lower()
                if not el_n or not gl_n:
                    return False
                if el_n == gl_n:
                    return True
                return len(el_n) >= 2 and bool(
                    re.search(rf"(?<![\w\u0900-\u097F]){re.escape(el_n)}(?![\w\u0900-\u097F])", gl_n)
                )

            for idx_item, (el, ev) in enumerate(zip(exp_labels, exp_vals)):
                if not _label_matches(el, got_labels[idx_item]):
                    return False, f"Category order/mapping mismatch at position {idx_item + 1}: expected '{el}', got '{got_labels[idx_item]}'."
                gv = got_vals_primary[idx_item]
                if ev is None:
                    if gv is not None:
                        return False, f"Missing value at '{el}' was replaced with {gv} instead of null/missing."
                elif gv is None:
                    return False, f"Supplied value {ev} for '{el}' is missing in {ctype}."
                else:
                    tol = max(1e-3, abs(ev) * 1e-4)
                    if abs(gv - ev) > tol:
                        return False, f"Value mismatch for category '{el}': expected {ev}, got {gv}."
            if isinstance(exp_series, list) and len(exp_series) > 1:
                if len(got_series) < len(exp_series):
                    return False, f"Expected {len(exp_series)} series in {ctype}, got {len(got_series)}."
                for s_idx, es in enumerate(exp_series):
                    es_vals = [None if v is None else float(v) for v in (es.get("values") or []) if v is None or _is_finite_num(v)]
                    gs_vals = [None if v is None else float(v) for v in (got_series[s_idx].get("values") or []) if v is None or _is_finite_num(v)]
                    if len(es_vals) != len(gs_vals):
                        return False, f"Series {s_idx + 1} ('{es.get('name', '')}') length mismatch."
                    for ev, gv in zip(es_vals, gs_vals):
                        if (ev is None) != (gv is None) or (ev is not None and gv is not None and abs(gv - ev) > max(1e-3, abs(ev) * 1e-4)):
                            return False, f"Series {s_idx + 1} ('{es.get('name', '')}') values do not match supplied data."
        else:
            if exp_labels:
                got_labels_low = [str(l).strip().lower() for l in (data.get("labels") or [])]
                if len(got_labels_low) != len(exp_labels):
                    return False, f"Expected {len(exp_labels)} category labels in {ctype}, got {len(got_labels_low)}."
                used_lbl_idx: set[int] = set()
                for el in exp_labels:
                    el_n = re.sub(r"\s+", " ", str(el or "").strip()).lower()
                    hit = next(
                        (
                            j for j, gl in enumerate(got_labels_low)
                            if j not in used_lbl_idx
                            and (
                                el_n == gl
                                or (len(el_n) >= 2 and bool(re.search(rf"(?<![\w\u0900-\u097F]){re.escape(el_n)}(?![\w\u0900-\u097F])", gl)))
                            )
                        ),
                        None,
                    )
                    if hit is None:
                        return False, f"Supplied category label '{el}' missing or duplicate count mismatch in {ctype}."
                    used_lbl_idx.add(hit)
            if exp_vals:
                got_vals = _extract_numeric_series_values(comp)
                finite_exp = [v for v in exp_vals if v is not None]
                if len(got_vals) != len(finite_exp):
                    return False, f"Expected {len(finite_exp)} numerical values in {ctype}, got {len(got_vals)}."
                used_val_idx: set[int] = set()
                for ev in finite_exp:
                    tol = max(1e-3, abs(ev) * 1e-4)
                    hit = next((j for j, gv in enumerate(got_vals) if j not in used_val_idx and abs(gv - ev) <= tol), None)
                    if hit is None:
                        return False, f"Supplied numerical value {ev} missing or duplicate mismatch in {ctype}."
                    used_val_idx.add(hit)
        if exp_pts:
            got_pts = _extract_scatter_points(comp)
            if len(got_pts) != len(exp_pts):
                return False, f"Expected {len(exp_pts)} scatter points in {ctype}, got {len(got_pts)}."
            used_pt_idx: set[int] = set()
            for pt in exp_pts:
                px, py = float(pt["x"]), float(pt["y"])
                hit = next(
                    (j for j, (gx, gy) in enumerate(got_pts) if j not in used_pt_idx and abs(gx - px) <= 1e-3 and abs(gy - py) <= 1e-3),
                    None,
                )
                if hit is None:
                    return False, f"Supplied scatter point ({px}, {py}) missing or unmatched in {ctype}."
                used_pt_idx.add(hit)

    # 4b. Ranking criterion vs plotted quantity distinction (e.g. rank top economies by GDP while plotting population)
    if isinstance(req_lu, dict) and req_lu.get("plotted_quantity") and ctype in ("bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"):
        plotted_q = str(req_lu["plotted_quantity"]).lower()
        metric_corpus = " ".join([
            str(comp.get("title") or ""),
            str(data.get("title") or ""),
            str(data.get("y_label") or ""),
            str(data.get("source_note") or ""),
            " ".join(str(s.get("name") or "") for s in (data.get("series") or []) if isinstance(s, dict)),
        ]).lower()
        if plotted_q == "population" and "gdp" in metric_corpus and "population" not in metric_corpus:
            return False, "Chart plotted GDP instead of requested Population metric."

    # 5. Normalized expression & bounded numerical equivalence verification for user-supplied equations
    if provenance == "user_supplied" and isinstance(eq_or_data, str) and eq_or_data.strip():
        if ctype in ("math_graph", "interactive_widget", "interactive_demo"):
            req_rhs = re.sub(r"^\s*[A-Za-z_][A-Za-z0-9_]{0,15}(?:\s*\([^)]*\))?\s*=\s*", "", eq_or_data.strip())
            got_exprs: list[str] = []
            if str(data.get("expression") or "").strip():
                got_exprs.append(str(data["expression"]).strip())
            for item_e in (data.get("expressions") or []):
                e_txt = str(item_e.get("expr") if isinstance(item_e, dict) else item_e or "").strip()
                if e_txt and e_txt not in got_exprs:
                    got_exprs.append(e_txt)
            for item_s in (data.get("series") or []):
                if isinstance(item_s, dict) and str(item_s.get("expr") or "").strip():
                    s_txt = str(item_s["expr"]).strip()
                    if s_txt not in got_exprs:
                        got_exprs.append(s_txt)
            if not got_exprs:
                return False, "Mathematical component contains no plottable expression."
            got_rhs = re.sub(r"^\s*[A-Za-z_][A-Za-z0-9_]{0,15}(?:\s*\([^)]*\))?\s*=\s*", "", got_exprs[0])

            expr_corpus = " ".join(got_exprs).lower().replace("**", "^")
            req_expr_l = req_rhs.lower().replace("**", "^")
            for fn_tok in ("sin", "cos", "tan", "exp", "log", "sqrt", "normpdf"):
                if re.search(rf"\b{fn_tok}\b", req_expr_l) and fn_tok not in expr_corpus:
                    if not (fn_tok == "log" and "ln" in expr_corpus):
                        return False, f"Requested function '{fn_tok}' missing from plotted expression."

            var_sym = str(data.get("variable") or "x").strip() or "x"
            got_env: dict[str, float] = {}
            for ck, cv in (data.get("constants") or {}).items():
                try:
                    got_env[str(ck).strip()] = float(cv["value"] if isinstance(cv, dict) else cv)
                except Exception:
                    pass
            for p in (data.get("parameters") or []):
                if isinstance(p, dict) and p.get("id"):
                    try:
                        got_env[str(p["id"]).strip()] = float(p.get("default", 1.0))
                    except Exception:
                        pass
            extra_vars = set(got_env.keys())
            req_tokens = [
                t for t in re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\b", req_rhs)
                if t not in _SAFE_FUNCS and t not in _SAFE_CONSTS
            ]
            req_var = var_sym if var_sym in req_tokens else (req_tokens[0] if len(set(req_tokens) - extra_vars) == 1 else var_sym)
            req_extra = set(req_tokens) - {req_var}
            missing_params = req_extra - extra_vars
            if missing_params and any(len(s) > 1 or s not in (var_sym,) for s in missing_params):
                return False, f"Requested symbol(s) {sorted(missing_params)} missing from component parameters/constants."

            dom_raw = data.get("domain") if isinstance(data.get("domain"), dict) else {}
            x_min = float(dom_raw["min"]) if "min" in dom_raw else float(data.get("x_min", -5.0))
            x_max = float(dom_raw["max"]) if "max" in dom_raw else float(data.get("x_max", 5.0))
            if x_max <= x_min:
                return False, f"Invalid mathematical domain [{x_min}, {x_max}]."

            try:
                c_req = SafeMathExpression(req_rhs, extra_vars=req_extra | extra_vars, variable=req_var)
                c_got = SafeMathExpression(got_rhs, extra_vars=extra_vars, variable=var_sym)
                span = x_max - x_min
                eps = min(1e-3, span * 1e-4)
                probe_xs = [
                    x_min + eps,
                    x_min + span * 0.15,
                    x_min + span * 0.35,
                    x_min + span * 0.50,
                    x_min + span * 0.65,
                    x_min + span * 0.85,
                    x_max - eps,
                ]
                if x_min < 0.0 < x_max:
                    probe_xs.append(0.0)
                checked_pts = 0
                for px in probe_xs:
                    env_req = {**got_env, req_var: px}
                    env_got = {**got_env, var_sym: px}
                    y_req = c_req.eval(env_req)
                    y_got = c_got.eval(env_got)
                    if y_req is None:
                        continue
                    if y_got is None:
                        return False, f"Plotted formula failed at valid point {var_sym}={px:g}."
                    checked_pts += 1
                    tol = max(1e-3, abs(y_req) * 1e-3)
                    if abs(y_got - y_req) > tol:
                        return False, (
                            f"Plotted equation '{got_rhs}' diverges numerically from requested '{req_rhs}' "
                            f"at {var_sym}={px:g} (expected {y_req}, got {y_got})."
                        )
                if checked_pts < 2:
                    return False, f"Requested domain [{x_min}, {x_max}] yielded insufficient valid sample points."
            except ValueError as ve:
                return False, f"Equation compilation failed verification: {ve}"

    # 6. Offline ungrounded empirical chart & provenance guard
    if provenance == "unavailable_offline" and ctype in ("bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"):
        if not bool(data.get("illustrative", False)):
            return False, "Unverified offline empirical statistics cannot be charted without supplied data, Vault source, or explicit illustrative framing."
    if provenance in ("reference_or_vault", "model_estimated_historical") and ctype in ("bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"):
        if not str(data.get("source_note") or "").strip():
            return False, f"Reference chart ({ctype}) must declare a clear 'source_note' (Vault file or qualified historical reference period/metric)."

    # 7. Subject relevance, anti-placeholder-sine, & explanation-vs-graph consistency
    corpus = _collect_component_corpus(comp)
    for bad_ph in ("lorem ipsum", "placeholder", "todo", "tbd"):
        if bad_ph in str(comp.get("title") or "").lower():
            return False, f"Component title contains placeholder text ('{bad_ph}')."

    subj_tokens = [
        t for t in re.findall(r"[a-zA-Z0-9]{3,}", (subj_req or "").lower())
        if t not in _SUBJECT_STOPWORDS
    ]
    if ctype == "math_graph" and not re.search(r"\b(?:sin|cos|trig|wave|oscill|harmonic|fourier|periodic|pendulum|ac|signal|frequency|phase|circle)\b", cmd_low):
        exprs_text = " ".join(
            [str(e.get("expr") if isinstance(e, dict) else e) for e in (data.get("expressions") or [])]
            + [str(s.get("expr") or "") for s in (data.get("series") or []) if isinstance(s, dict)]
        ).lower()
        if re.fullmatch(r"[\s\d.*+\-/()]*\b(?:sin|cos)\s*\([^()]+\)[\s\d.*+\-/()]*", exprs_text.strip() or ""):
            return False, "Unrelated trigonometric sine/cosine function substituted for non-periodic subject."

    # Check consistency between explicit single-parameter claims in explanation and graph constants
    if final_output and ctype in ("math_graph", "interactive_widget", "interactive_demo"):
        comp_consts = {}
        for ck, cv in (data.get("constants") or {}).items():
            try:
                comp_consts[str(ck).lower()] = float(cv["value"] if isinstance(cv, dict) else cv)
            except Exception:
                pass
        for p in (data.get("parameters") or []):
            if isinstance(p, dict) and p.get("id"):
                try:
                    comp_consts[str(p["id"]).lower()] = float(p.get("default", 0.0))
                except Exception:
                    pass
        for sym_pat, keys in ((r"(?:\\lambda|λ|lambda)", ("lam", "lambda")), (r"(?:\\mu|μ|mu)", ("mu",)), (r"(?:\\sigma|σ|sigma)", ("sigma",))):
            matches = re.findall(rf"\b{sym_pat}\s*=\s*(-?\d+(?:\.\d+)?)", final_output, re.IGNORECASE)
            distinct_vals = {float(v) for v in matches}
            if len(distinct_vals) == 1:
                stated_v = next(iter(distinct_vals))
                matched_k = next((k for k in keys if k in comp_consts), None)
                if matched_k is not None and abs(comp_consts[matched_k] - stated_v) > 1e-2:
                    return False, f"Explanation states {matched_k}={stated_v:g} while graph plotted {matched_k}={comp_consts[matched_k]:g}."

    if subj_tokens and len(corpus) > 0:
        corpus_words = re.findall(r"[\w\u0900-\u097F]{4,}", corpus)
        matched = False
        for tok in subj_tokens:
            if tok in corpus or (len(tok) >= 5 and tok[:4] in corpus):
                matched = True
                break
            if len(tok) >= 5 and any(
                abs(len(cw) - len(tok)) <= 3 and difflib.SequenceMatcher(None, tok, cw).ratio() >= 0.78
                for cw in corpus_words
            ):
                matched = True
                break
            for eq in _NOTATION_EQUIVS.get(tok, ()):
                if eq in corpus:
                    matched = True
                    break
            if matched:
                break
        if not matched and not (provenance == "user_supplied" and isinstance(eq_or_data, dict)):
            return False, f"Component '{ctype}' ('{comp.get('title', '')}') does not appear semantically aligned with subject '{subj_req}'."

    return True, "OK"

_PLOTTING_CODE_SUBSTITUTION_RE = re.compile(
    r"```(?:python|py)?[\s\S]*?(?:import\s+matplotlib|from\s+matplotlib|plt\.plot|plt\.show|plt\.figure)",
    re.IGNORECASE,
)


def _component_has_valid_payload(comp: dict[str, Any]) -> bool:
    """Confirm a Canvas visual component actually holds valid, safe, renderable data."""
    if not isinstance(comp, dict):
        return False
    ok, clean, _ = validate_visual_component(comp)
    if not ok or not isinstance(clean, dict):
        return False
    ctype = normalize_component_type(clean.get("type"))
    data = clean.get("data") or {}
    if ctype == "math_graph":
        series = data.get("series") or []
        return bool(series) and all(isinstance(s, dict) and sum(1 for pt in (s.get("points") or []) if pt.get("y") is not None) >= 2 for s in series)
    if ctype in ("line_chart", "bar_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"):
        series = data.get("series") or []
        return bool(series) and any(isinstance(s, dict) and len(s.get("values") or []) >= 1 for s in series)
    if ctype == "flowchart":
        return len(data.get("nodes") or []) >= 1
    if ctype == "educational_diagram":
        return bool(data.get("kind")) and any(
            bool(data.get(k)) for k in ("nodes", "items", "values", "levels")
        )
    if ctype in ("interactive_calculator", "interactive_demo", "interactive_widget"):
        tpl = str(data.get("widget_type") or data.get("template") or "").strip().lower()
        return tpl in ALLOWED_WIDGET_TEMPLATES
    if ctype == "comparison":
        return len(data.get("items") or []) >= 2
    if ctype == "metric_summary":
        return len(data.get("metrics") or []) >= 1
    if ctype == "timeline":
        return len(data.get("steps") or []) >= 1
    if ctype == "quiz":
        return len(data.get("questions") or []) >= 1
    if ctype == "flashcards":
        return len(data.get("cards") or []) >= 1
    if ctype == "image_gallery":
        return len(data.get("images") or []) >= 1
    return True


@dataclass
class VerificationReport:
    verified: bool
    checks: list[dict[str, Any]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    outcomes: list[dict[str, Any]] = field(default_factory=list)
    overall_status: str = "completed"  # completed | partially_completed | failed
    delivery_stage: str = "text_delivered"  # delivered_validated | rendered_confirmed | render_failed | text_delivered
    verified_basis: str = "response_delivered"  # objective_verified | response_delivered | unverified | failed

    @property
    def summary(self) -> str:
        if not self.checks and not self.outcomes:
            return "No verifiable external artifacts or OS side-effects required."
        if self.outcomes:
            v = sum(1 for o in self.outcomes if o.get("status") == OutcomeStatus.VERIFIED)
            t = len(self.outcomes)
            if self.verified:
                if self.verified_basis == "response_delivered":
                    return f"Response delivered cleanly ({v}/{t} delivery criteria met; unverified prose)."
                return f"Objective verification passed ({v}/{t} required outcomes verified)."
            return f"Partial/incomplete verification ({v}/{t} outcomes verified): {'; '.join(self.failures)}"
        passed = sum(1 for c in self.checks if c["passed"])
        if self.verified:
            return f"Independent verification passed ({passed}/{len(self.checks)} checks)."
        return f"Verification flagged {len(self.failures)} issue(s): {'; '.join(self.failures)}"


def _normalize_match_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).casefold()


def _recipient_matches(expected: str, candidate: str) -> bool:
    exp_n = _normalize_match_text(expected)
    if not exp_n:
        return True
    cand_raw = (candidate or "").strip()
    if not cand_raw:
        return False
    if _normalize_match_text(cand_raw) == exp_n:
        return True
    first_line = _normalize_match_text(cand_raw.splitlines()[0])
    return bool(first_line and first_line == exp_n)


def _payload_matches(expected: str, candidate: str, *, allow_line_match: bool = False) -> bool:
    exp_n = _normalize_match_text(expected)
    if not exp_n:
        return True
    cand_raw = (candidate or "").strip()
    if not cand_raw:
        return False
    if _normalize_match_text(cand_raw) == exp_n:
        return True
    if allow_line_match:
        return any(_normalize_match_text(line) == exp_n for line in cand_raw.splitlines() if line.strip())
    return False


def _url_host_matches(target_site: str, url: str, title: str = "") -> bool:
    target_l = _normalize_match_text(target_site)
    if not target_l:
        return True
    try:
        from urllib.parse import urlparse
        parsed = urlparse(url or "")
        host = (parsed.hostname or "").lower().lstrip(".")
    except Exception:
        host = ""
    if host.startswith("www."):
        host = host[4:]
    clean_t = re.sub(r"^https?://", "", target_l).split("/")[0].split(":")[0]
    if clean_t.startswith("www."):
        clean_t = clean_t[4:]
    if not clean_t:
        return True
    if "." in clean_t or clean_t == "localhost":
        return host == clean_t or host.endswith("." + clean_t)
    host_labels = [lbl for lbl in host.split(".") if lbl]
    return clean_t in host_labels


class VerificationEngine:
    """Performs post-task objective verification across documents, code, files, apps, and browser/media."""

    def __init__(self, tools: Any = None) -> None:
        self.tools = tools

    def verify_task(
        self,
        command: str,
        step_records: list[dict[str, Any]],
        task_id: str = "",
        conversation_id: str = "",
        contract: TaskContract | None = None,
        components: list[dict[str, Any]] | None = None,
        final_output: str = "",
        frontend_render_ok: bool | None = None,
    ) -> VerificationReport:
        report = VerificationReport(verified=True)
        cmd_lower = (command or "").lower()
        comps = [c for c in (components or []) if isinstance(c, dict)]
        clean_out = sanitize_model_output(final_output or "")

        # Never accept bare role-label leakage as a valid completed answer
        if final_output and clean_out.strip().lower() in ("assistant", "user", "system", "model"):
            report.verified = False
            report.failures.append("Response contained invalid protocol/role token leakage.")

        # 1. Inspect every produced file artifact independently on disk (NEVER register read-only inputs or temp screenshots!)
        _READ_ONLY_OPS = {"read", "read_pdf", "exists", "list", "search", "find", "inspect", "duplicates", "organize_preview"}
        seen_paths: set[str] = set()
        disk_checks: list[dict[str, Any]] = []
        for step in step_records:
            if not step.get("success"):
                continue
            data = step.get("data") or {}
            tname = str(step.get("tool_name") or "").lower()
            op = str((step.get("params") or {}).get("operation") or data.get("operation") or "").lower()
            src_role = str(data.get("source_role") or step.get("source_role") or "").strip().lower()
            if (
                src_role in ("input_source", "read_only", "temp_file", "executed_source")
                or data.get("temporary")
                or (tname == "file_manager" and op in _READ_ONLY_OPS)
                or tname == "code_runner"
            ):
                continue
            fpath = data.get("file_path") or data.get("dst")
            if fpath and str(fpath) not in seen_paths:
                seen_paths.add(str(fpath))
                p = Path(str(fpath))
                chk = self._verify_file_on_disk(p, command, data)
                chk_record = {**chk, "path": str(p)}
                disk_checks.append(chk_record)
                report.checks.append(chk)
                if not chk["passed"]:
                    report.verified = False
                    report.failures.append(chk["detail"])
                elif p.exists() and p.is_file():
                    art = db.register_artifact(
                        file_path=p,
                        artifact_type=p.suffix.lstrip(".").lower() or "file",
                        task_id=task_id,
                        conversation_id=conversation_id,
                        verified=True,
                        verification_summary=chk["detail"],
                    )
                    report.artifacts.append(art)

        # 2. Enforce deliverable expectations primarily from authoritative TaskContract
        # (only using command regexes when contract is absent OR to identify requested Office subtype inside DOCUMENT_CREATION/MODIFICATION)
        contract_delivs = list(getattr(contract, "deliverables", []) or []) if contract is not None else []
        contract_intent = str(getattr(contract, "intent", "") or "") if contract is not None else ""
        contract_action_mode = str(getattr(contract, "action_mode", "") or "") if contract is not None else ""
        contract_exclusions = {str(x).lower() for x in (getattr(contract, "exclusions", []) or [])} if contract is not None else set()
        contract_outcome_keys = {str(getattr(o, "key", "") or "") for o in (getattr(contract, "required_outcomes", []) or [])} if contract is not None else set()
        contract_has_doc_req = any(getattr(d, "type", "") == "document" and getattr(d, "required", False) for d in contract_delivs)
        is_explanatory = contract is not None and contract_action_mode == "explanatory"
        allows_office_check = (
            not is_explanatory
            and "create_document" not in contract_exclusions
            and (
                contract is None
                or contract_has_doc_req
                or contract_intent in ("document_creation", "document_modification", "combined_workflow")
            )
        )
        create_verb = bool(re.search(r"\b(?:create|make|build|generate|prepare|draft|write|export|save|produce)\b", cmd_lower))
        analysis_verb = bool(re.search(r"\b(?:read|solve|answer|summar(?:y|ize)|extract|inspect|analy[sz]e|explain|from\s+(?:the\s+)?(?:attached|uploaded))\b", cmd_lower))
        wants_word = (
            False if (not allows_office_check or "create_docx" in contract_exclusions) else bool(
                re.search(r"\b(?:word\s+(?:blank\s+)?doc(?:ument)?|microsoft\s+word|blank\s+word|\.docx|in\s+word)\b", cmd_lower)
                or (re.search(r"\bword\b", cmd_lower) and re.search(r"\b(?:document|notes|report|essay|blank)\b", cmd_lower) and create_verb)
            )
        )
        wants_excel = (
            False if (not allows_office_check or "create_xlsx" in contract_exclusions) else bool(
                re.search(r"\b(?:excel|spreadsheet|\.xlsx|expense\s+tracker|workbook)\b", cmd_lower) and (create_verb or "expense tracker" in cmd_lower)
            )
        )
        wants_ppt = (
            False if (not allows_office_check or "create_pptx" in contract_exclusions or "create_ppt" in contract_exclusions) else bool(
                re.search(r"\b(?:powerpoint|presentation|pptx?|slide\s*deck|slides)\b|\.(?:pptx?|ppt)\b", cmd_lower)
                and (create_verb or re.search(r"\b(?:\d+\s*[-\s]?\s*slides?|pptx?)\b|\.(?:pptx?|ppt)\b", cmd_lower))
                and not analysis_verb
            )
        )
        wants_pdf = (
            False if (not allows_office_check or "create_pdf" in contract_exclusions) else bool(
                re.search(r"\b(?:pdf\s+document|create\s+(?:a\s+)?pdf|revision\s+pdf|save\s+as\s+pdf|export\s+(?:to|as)\s+pdf|generate\s+(?:a\s+)?pdf)\b", cmd_lower)
            )
        )
        wants_c_test = (
            False if (is_explanatory or "execute_code" in contract_exclusions)
            else (
                (contract_intent in ("code_execution", "debugging") or "code_ran" in contract_outcome_keys or "tests_passed" in contract_outcome_keys)
                if contract is not None
                else bool(re.search(r"\b(?:c|c\+\+)\s+(?:program|code|script)\b", cmd_lower) and re.search(r"\b(?:test|compile|run)\b", cmd_lower))
            )
        )
        wants_organize = (
            (contract_intent == "file_management" and "organize" in cmd_lower)
            if contract is not None
            else bool(re.search(r"\borganize\b", cmd_lower) and re.search(r"\b(?:folder|downloads|directory|desktop|documents)\b", cmd_lower))
        )

        exts_created = {Path(p).suffix.lower() for p in seen_paths}
        # Also allow edit_active_word verified via COM
        com_word_ok = any(
            s.get("tool_name") == "office_suite"
            and s.get("success")
            and (s.get("params") or {}).get("mode") == "edit_active_word"
            for s in step_records
        )

        if "create_pdf" in contract_exclusions and ".pdf" in exts_created:
            report.verified = False
            report.failures.append("Excluded PDF file creation occurred despite explicit user exclusion.")
        if ("create_pptx" in contract_exclusions or "create_ppt" in contract_exclusions) and ".pptx" in exts_created:
            report.verified = False
            report.failures.append("Excluded PowerPoint creation occurred despite explicit user exclusion.")
        if "create_docx" in contract_exclusions and ".docx" in exts_created:
            report.verified = False
            report.failures.append("Excluded Word document creation occurred despite explicit user exclusion.")
        if "create_xlsx" in contract_exclusions and ".xlsx" in exts_created:
            report.verified = False
            report.failures.append("Excluded Excel workbook creation occurred despite explicit user exclusion.")

        if wants_word and ".docx" not in exts_created and not com_word_ok:
            report.verified = False
            report.failures.append("Requested a Word (.docx) document, but none was created and verified.")
        if wants_excel and ".xlsx" not in exts_created:
            report.verified = False
            report.failures.append("Requested an Excel (.xlsx) spreadsheet, but none was created and verified.")
        if wants_ppt and ".pptx" not in exts_created:
            report.verified = False
            report.failures.append("Requested a PowerPoint (.pptx) presentation, but none was created and verified.")
        if wants_pdf and ".pdf" not in exts_created:
            report.verified = False
            report.failures.append("Requested a PDF (.pdf) document, but none was created and verified.")

        if wants_c_test:
            code_steps = [s for s in step_records if s.get("tool_name") == "code_runner"]
            if not code_steps or not any(
                s.get("success")
                and int((s.get("data") or {}).get("return_code", (s.get("data") or {}).get("returncode", -1))) == 0
                for s in code_steps
            ):
                report.verified = False
                report.failures.append("Requested compiled/executed code verification, but execution did not succeed.")

        if wants_organize:
            org_steps = [s for s in step_records if s.get("tool_name") == "file_manager" and "organize" in str(s.get("params", {}).get("operation", "")).lower()]
            if not org_steps or not any(s.get("success") for s in org_steps):
                report.verified = False
                report.failures.append("No directory organization step was executed and verified.")

        # 3. Verify app launch claims
        for step in step_records:
            if step.get("tool_name") in ("desktop_automation", "app_launcher") and step.get("success"):
                params = step.get("params") or {}
                d = step.get("data") or {}
                if params.get("action") == "open_app" and params.get("app_name"):
                    app = str(params["app_name"])
                    w = find_window_by_pattern(app)
                    passed = bool(w) or bool(d.get("process_active"))
                    report.checks.append({
                        "target": f"app:{app}",
                        "passed": passed,
                        "detail": (
                            f"Window verified for {app}"
                            if w
                            else (f"Process active for {app}" if d.get("process_active") else f"No active window or process verified for {app}")
                        ),
                    })

        # 4. Evaluate objective-level outcomes & deliverables from TaskContract
        if contract and contract.required_outcomes:
            self._evaluate_contract_outcomes(
                report,
                contract,
                step_records,
                exts_created,
                components=comps,
                final_output=clean_out,
                frontend_render_ok=frontend_render_ok,
                disk_checks=disk_checks,
            )

        # Executable contracts MUST NEVER succeed with zero tool steps (unless pure clarification mode)
        if (
            contract
            and getattr(contract, "action_mode", "") in ("executable", "preparation")
            and bool(getattr(contract, "allowed_tools", []))
            and getattr(contract, "response_mode", "") != "clarification"
            and not step_records
        ):
            report.verified = False
            msg_no_steps = "No authorized operational tool was executed for this executable request."
            if msg_no_steps not in report.failures:
                report.failures.append(msg_no_steps)

        # Unresolved auth or disambiguation blocks cannot be marked verified/completed
        has_auth_blocker = any(
            bool((s.get("data") or {}).get("auth_required"))
            or any(bool(((s.get("data") or {}).get("auth_state") or {}).get(k)) for k in ("has_login_form", "has_2fa", "has_captcha", "session_expired"))
            for s in step_records[-2:]
        )
        has_disamb_blocker = any(bool((s.get("data") or {}).get("disambiguation_required")) for s in step_records[-1:])
        if has_auth_blocker or has_disamb_blocker:
            report.verified = False

        partial_outcomes = any(o.get("status") == OutcomeStatus.PARTIAL for o in report.outcomes)
        failed_outcomes = any(o.get("status") == OutcomeStatus.FAILED for o in report.outcomes)
        unverified_req = any(
            o.get("status") == OutcomeStatus.UNVERIFIED
            and next((r.required for r in (contract.required_outcomes if contract else []) if r.key == o.get("key")), True)
            for o in report.outcomes
        )
        if failed_outcomes or partial_outcomes or unverified_req:
            report.verified = False
        if not report.verified:
            any_ok = (
                partial_outcomes
                or any(o.get("status") == OutcomeStatus.VERIFIED for o in report.outcomes)
                or any(c.get("passed") for c in report.checks)
                or any(s.get("success") for s in step_records)
            )
            if unverified_req and not failed_outcomes and not partial_outcomes:
                report.overall_status = "unverified" if any_ok else "failed"
            else:
                report.overall_status = "partial" if partial_outcomes else ("partially_completed" if any_ok else "failed")
            report.verified_basis = "failed" if report.overall_status == "failed" else "unverified"
        else:
            report.overall_status = "completed"
            has_objective_checks = bool(
                report.artifacts
                or comps
                or (
                    contract
                    and (
                        getattr(contract, "action_mode", "") in ("executable", "preparation")
                        or bool(getattr(contract, "allowed_tools", []))
                    )
                )
                or any(
                    o.get("key") not in ("answer_streamed", "explanation_delivered", "clarification_or_direct", "clarification_requested")
                    for o in report.outcomes
                )
                or any(c.get("target") and str(c.get("target")).startswith(("app:", "/")) for c in report.checks)
            )
            report.verified_basis = "objective_verified" if has_objective_checks else "response_delivered"

        if frontend_render_ok is False:
            report.delivery_stage = "render_failed"
        elif comps and frontend_render_ok is True:
            report.delivery_stage = "rendered_confirmed"
        elif comps:
            report.delivery_stage = "delivered_validated"
        else:
            report.delivery_stage = "text_delivered"

        return report

    def _evaluate_contract_outcomes(
        self,
        report: VerificationReport,
        contract: TaskContract,
        step_records: list[dict[str, Any]],
        exts_created: set[str],
        components: list[dict[str, Any]] | None = None,
        final_output: str = "",
        frontend_render_ok: bool | None = None,
        disk_checks: list[dict[str, Any]] | None = None,
    ) -> None:
        svc_l = (contract.service or "").lower()
        browser_steps = [s for s in step_records if s.get("tool_name") == "browser_control"]
        app_steps = [s for s in step_records if s.get("tool_name") in ("desktop_automation", "app_launcher")]
        code_steps = [s for s in step_records if s.get("tool_name") == "code_runner"]
        comps = list(components or [])
        req_visuals = contract.required_visual_deliverables() if hasattr(contract, "required_visual_deliverables") else []

        for req in contract.required_outcomes:
            key = req.key
            status = OutcomeStatus.UNVERIFIED
            detail = ""

            if key == "app_open":
                app_req = str(contract.application or "").strip().lower()
                _browser_names = ("chrome", "google chrome", "edge", "msedge", "microsoft edge", "firefox", "brave", "browser")
                wants_browser_app = (not app_req) or any(bn in app_req for bn in _browser_names)
                app_ok = any(
                    s.get("success") and (
                        (
                            (s.get("params") or {}).get("action") == "open_app"
                            and (
                                bool((s.get("data") or {}).get("window_title"))
                                or bool((s.get("data") or {}).get("process_active"))
                                or bool(find_window_by_pattern(str((s.get("params") or {}).get("app_name") or app_req)))
                            )
                        )
                        or (
                            app_req
                            and app_req in str((s.get("data") or {}).get("window_title") or "").lower()
                        )
                    )
                    for s in app_steps
                ) or (
                    wants_browser_app
                    and any(
                        bool((s.get("data") or {}).get("browser_channel"))
                        and bool((s.get("data") or {}).get("url") or (s.get("data") or {}).get("origin"))
                        and s.get("success")
                        for s in browser_steps
                    )
                )
                status = OutcomeStatus.VERIFIED if app_ok else OutcomeStatus.FAILED
                detail = f"{contract.application or 'Application'} session verified active" if app_ok else f"Failed to verify active session for {contract.application or 'application'}"

            elif key in ("site_loaded", "browser_verified"):
                if getattr(contract, "intent", "") == "web_research":
                    site_ok = any(
                        s.get("success")
                        and str((s.get("data") or {}).get("url") or "").startswith(("http://", "https://", "file://"))
                        and _http_status_ok(s.get("data") or {})
                        and (
                            bool((s.get("data") or {}).get("results"))
                            or len(str((s.get("data") or {}).get("text") or "").strip()) >= 40
                            or int((s.get("data") or {}).get("length") or 0) >= 40
                            or len(str(s.get("output") or "").strip()) >= 60
                            or bool((s.get("data") or {}).get("visible_lines"))
                        )
                        for s in browser_steps
                    )
                    detail = "Web research source retrieved" if site_ok else "Browser step ran, but target research content was not verified"
                else:
                    target_raw = str(getattr(contract, "target_resource", "") or contract.service or "").strip()
                    candidates = [c for c in (svc_l, target_raw) if c]
                    site_ok = any(
                        s.get("success")
                        and _http_status_ok(s.get("data") or {})
                        and str((s.get("data") or {}).get("url") or "").strip().lower() not in ("", "about:blank", "chrome-error://chromewebdata/")
                        and (
                            not candidates
                            or any(
                                _url_host_matches(
                                    cand,
                                    str((s.get("data") or {}).get("url") or ""),
                                    str((s.get("data") or {}).get("title") or ""),
                                )
                                for cand in candidates
                            )
                        )
                        for s in browser_steps
                    )
                    label_site = getattr(contract, "target_resource", "") or contract.service or "Target page"
                    detail = f"{label_site} loaded" if site_ok else f"Target site '{label_site}' did not load"
                status = OutcomeStatus.VERIFIED if site_ok else OutcomeStatus.FAILED

            elif key in ("channel_identified", "video_belongs_to_channel"):
                req_ch_ent = next((e for e in (contract.entities or []) if getattr(e, "entity_type", "") == "youtube_channel"), None)
                ch_tokens = [tok.lower() for tok in re.findall(r"[A-Za-z0-9]{2,}", getattr(req_ch_ent, "raw_text", "") or "")]
                def _step_matches_channel(s: dict[str, Any]) -> bool:
                    if not s.get("success"):
                        return False
                    d = s.get("data") or {}
                    if bool(d.get("channel_matched")):
                        return True
                    ms = d.get("media_state") if isinstance(d.get("media_state"), dict) else {}
                    ch_blob = " ".join([
                        str(d.get("channel_name") or ms.get("channel_name") or ""),
                        str(d.get("media_title") or ms.get("media_title") or ""),
                        str(d.get("title") or ""),
                        str(d.get("url") or ""),
                    ]).lower()
                    has_player_here = bool(d.get("has_active_player") or d.get("has_media") or ms.get("has_media"))
                    return bool(ch_tokens and has_player_here and all(tok in ch_blob for tok in ch_tokens))

                ch_ok = any(_step_matches_channel(s) for s in browser_steps)
                if not ch_ok and ch_tokens and self.tools is not None and any(s.get("success") for s in browser_steps):
                    bc = self.tools.get_tool("browser_control") if hasattr(self.tools, "get_tool") else None
                    if bc is not None and hasattr(bc, "has_active_page") and bc.has_active_page() and hasattr(bc, "probe_media_state"):
                        lp_ch = bc.probe_media_state(timeout=2.5)
                        if lp_ch.get("has_media"):
                            ch_blob = " ".join([
                                str(lp_ch.get("channel_name") or ""),
                                str(lp_ch.get("media_title") or ""),
                                str(lp_ch.get("url") or ""),
                            ]).lower()
                            ch_ok = all(tok in ch_blob for tok in ch_tokens)
                status = OutcomeStatus.VERIFIED if ch_ok else OutcomeStatus.FAILED
                detail = "Channel/video ownership confirmed from DOM" if ch_ok else "Requested channel/video match not verified"

            elif key == "media_playing":
                def _step_proves_playing(st: dict[str, Any]) -> bool:
                    if not st.get("success"):
                        return False
                    d = st.get("data") or {}
                    ms = d.get("media_state") if isinstance(d.get("media_state"), dict) else {}
                    if bool(d.get("ad_showing")) or bool(ms.get("ad_showing")):
                        return False
                    act = str((st.get("params") or {}).get("action") or "").lower()
                    if act in ("media_control", "media_action") and bool(d.get("playing_advancing")):
                        t1 = float(d.get("current_time_t1") or 0.0)
                        t2 = float(d.get("current_time_t2") or 0.0)
                        return t2 > t1 + 0.02
                    if bool(d.get("playing_advancing")) and not bool(d.get("paused", ms.get("paused", True))):
                        return True
                    return False

                play_ok = any(_step_proves_playing(s) for s in browser_steps)
                # Also accept verified time progression across consecutive live DOM observations (e.g., video played/seeked & advanced)
                if not play_ok:
                    obs_states = [
                        (s.get("data") or {}).get("media_state")
                        for s in browser_steps
                        if s.get("success")
                        and isinstance((s.get("data") or {}).get("media_state"), dict)
                        and (s.get("data") or {}).get("media_state", {}).get("has_media")
                        and not (s.get("data") or {}).get("media_state", {}).get("ad_showing")
                    ]
                    obs_times = [float(ms.get("current_time") or 0.0) for ms in obs_states]
                    final_not_paused = bool(obs_states) and not bool(obs_states[-1].get("paused", True))
                    if final_not_paused and len(obs_times) >= 2 and max(obs_times) > min(obs_times) + 0.25:
                        play_ok = True
                    # If the final explicit media observation is paused, do not accept an earlier play step
                    elif obs_states and bool(obs_states[-1].get("paused", False)):
                        play_ok = False
                live_probe: dict[str, Any] = {}
                has_hard_fail = any(
                    not s.get("success")
                    and not any(rec_k in str(s.get("error") or "").lower() for rec_k in ("unknown ref", "stale ref", "option_not_found"))
                    and any(k in str(s.get("error") or "").lower() for k in ("not found", "blocked", "timeout"))
                    for s in browser_steps
                )
                if not play_ok and not has_hard_fail and self.tools is not None and any(s.get("success") for s in browser_steps):
                    bc = self.tools.get_tool("browser_control") if hasattr(self.tools, "get_tool") else None
                    if bc is not None and hasattr(bc, "has_active_page") and bc.has_active_page() and hasattr(bc, "probe_media_state"):
                        live_probe = bc.probe_media_state(timeout=3.5)
                        if (
                            live_probe.get("has_media")
                            and not live_probe.get("paused")
                            and not live_probe.get("ad_showing")
                            and bool(live_probe.get("playing_advancing"))
                        ):
                            play_ok = True
                status = OutcomeStatus.VERIFIED if play_ok else OutcomeStatus.FAILED
                if not play_ok:
                    mc = next((s for s in reversed(browser_steps) if (s.get("params") or {}).get("action") in ("media_control", "media_action")), None)
                    detail = (mc or {}).get("error") or live_probe.get("error") or "Media playback time advancement was not verified"
                else:
                    mc = next((s for s in reversed(browser_steps) if _step_proves_playing(s)), None)
                    if mc:
                        d_mc = mc.get("data") or {}
                        ms_mc = d_mc.get("media_state") if isinstance(d_mc.get("media_state"), dict) else {}
                        t1_v = d_mc.get("current_time_t1", ms_mc.get("current_time", 0.0))
                        t2_v = d_mc.get("current_time_t2", ms_mc.get("current_time", 0.0))
                        detail = f"Playback advancing ({t1_v}s -> {t2_v}s)"
                    else:
                        detail = f"Live playback advancing ({live_probe.get('current_time_t1', 0.0)}s -> {live_probe.get('current_time_t2', 0.0)}s)"

            elif key == "media_paused":
                p_ok = any(
                    s.get("success")
                    and (s.get("params") or {}).get("action") in ("media_control", "media_action")
                    and bool((s.get("data") or {}).get("paused"))
                    for s in browser_steps
                )
                status = OutcomeStatus.VERIFIED if p_ok else OutcomeStatus.FAILED
                detail = "Player paused" if p_ok else "Pause state unverified"

            elif key == "file_verified":
                d_checks = list(disk_checks or [])
                all_disk_passed = bool(d_checks) and all(c.get("passed") for c in d_checks)
                tgt_file = str(getattr(contract, "target_resource", "") or "").strip()
                is_file_tgt = bool(
                    tgt_file
                    and Path(tgt_file).suffix.lower() in (
                        ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt",
                        ".pdf", ".txt", ".md", ".csv", ".py", ".c", ".cpp", ".ps1", ".zip", ".json",
                    )
                )
                tgt_match = True
                if is_file_tgt and d_checks:
                    tgt_p = Path(tgt_file)
                    tgt_name = tgt_p.name.casefold()
                    has_explicit_dir = bool(tgt_p.parent and str(tgt_p.parent) not in (".", ""))
                    if has_explicit_dir:
                        tgt_resolved = str(tgt_p.resolve()).casefold() if tgt_p.is_absolute() else str(tgt_p).replace("/", "\\").casefold()
                        tgt_match = any(
                            bool(c.get("passed"))
                            and (
                                (tgt_p.is_absolute() and str(Path(str(c.get("path") or c.get("target") or "")).resolve()).casefold() == tgt_resolved)
                                or (not tgt_p.is_absolute() and str(c.get("path") or c.get("target") or "").replace("/", "\\").casefold().endswith(tgt_resolved))
                            )
                            for c in d_checks
                        )
                    else:
                        tgt_match = any(
                            Path(str(c.get("path") or c.get("target") or "")).name.casefold() == tgt_name
                            and c.get("passed")
                            for c in d_checks
                        )
                f_ok = bool(exts_created) and all_disk_passed and tgt_match
                status = OutcomeStatus.VERIFIED if f_ok else OutcomeStatus.FAILED
                detail = "Output file verified on disk" if f_ok else "Document verification failed, mismatched, or missing"

            elif key in ("code_ran", "tests_passed"):
                def _code_step_ok(s: dict[str, Any]) -> bool:
                    if not s.get("success"):
                        return False
                    d = s.get("data") or {}
                    rc = d.get("return_code", d.get("returncode", -1))
                    if rc is None or int(rc) != 0:
                        return False
                    cf = d.get("changed_files")
                    if isinstance(cf, list) and cf:
                        return all(Path(str(p)).exists() for p in cf)
                    return True
                c_ok = any(_code_step_ok(s) for s in code_steps)
                status = OutcomeStatus.VERIFIED if c_ok else OutcomeStatus.FAILED
                detail = "Compiled/executed and output verified (exit code 0)" if c_ok else "Code execution/testing failed"

            elif key == "visual_rendered":
                valid_comps = [c for c in comps if _component_has_valid_payload(c)]
                missing_types: list[str] = []
                alignment_reasons: list[str] = []
                for dv in req_visuals:
                    matched = False
                    last_reason = ""
                    for c in valid_comps:
                        ok_align, reason_align = verify_visual_contract_alignment(
                            c, dv, contract, final_output=final_output
                        )
                        if ok_align:
                            matched = True
                            break
                        if reason_align:
                            last_reason = reason_align
                    if not matched:
                        missing_types.append(dv.exact_component_type or dv.type)
                        if last_reason:
                            alignment_reasons.append(last_reason)
                has_unrequested_plot_code = (
                    (not getattr(contract, "code_requested", False))
                    and bool(_PLOTTING_CODE_SUBSTITUTION_RE.search(final_output or ""))
                )
                vis_nec = str((getattr(contract, "visualization", {}) or {}).get("necessity") or "").strip().lower()
                visual_is_optional = (
                    (bool(req_visuals) and all(getattr(dv, "necessity", "explicit") in ("optional", "educational") for dv in req_visuals))
                    or (not req_visuals and vis_nec in ("optional", "educational"))
                )
                has_clean_prose = bool((final_output or "").strip()) and (final_output or "").strip().lower() not in ("assistant", "user", "system", "model")
                if frontend_render_ok is False:
                    status = OutcomeStatus.FAILED
                    detail = "Frontend failed to render the visual component cleanly in ARIA Canvas."
                elif (not valid_comps or missing_types) and visual_is_optional and has_clean_prose and not has_unrequested_plot_code:
                    status = OutcomeStatus.NOT_APPLICABLE
                    detail = "Optional visual illustration could not be structured cleanly; explanation delivered."
                elif not valid_comps or missing_types:
                    status = OutcomeStatus.FAILED
                    if has_unrequested_plot_code:
                        detail = "Required visual graph/diagram was omitted and substituted with unrequested Python plotting code."
                    elif alignment_reasons:
                        detail = "; ".join(dict.fromkeys(alignment_reasons))
                    else:
                        detail = f"Expected visual deliverable(s) {missing_types or ['component']} were not produced with valid renderable data."
                else:
                    status = OutcomeStatus.VERIFIED
                    caps_summary = sorted({cap for c in valid_comps for cap in get_component_capabilities(c)})
                    has_assumptions = any(isinstance(c.get("data"), dict) and bool(c["data"].get("assumptions")) for c in valid_comps)
                    has_math_plot = any(normalize_component_type(c.get("type")) in ("math_graph", "interactive_widget", "interactive_demo") for c in valid_comps)
                    notes: list[str] = []
                    if has_math_plot:
                        notes.append("bounded domain sampling")
                    if has_assumptions:
                        notes.append("includes model-stated scientific assumptions")
                    note_str = f"; notes={'; '.join(notes)}" if notes else ""
                    detail = (
                        f"Validated {len(valid_comps)} visual component(s) "
                        f"({', '.join(normalize_component_type(c.get('type')) for c in valid_comps)}; "
                        f"capabilities={caps_summary}{note_str})"
                    )

            elif key == "source_code_included":
                has_fence = bool(re.search(r"```[a-zA-Z0-9+#\-]*\n[\s\S]{10,}?```", final_output or ""))
                status = OutcomeStatus.VERIFIED if has_fence else OutcomeStatus.FAILED
                detail = "Requested code block included cleanly" if has_fence else "User requested code, but no valid code block was delivered."

            elif key in ("explanation_delivered", "answer_streamed", "clarification_or_direct"):
                txt = (final_output or "").strip()
                txt_low = txt.lower()
                capability_denial = bool(re.search(
                    r"\b(?:don'?t\s+have\s+(?:file[\s\-]?upload|access\s+to\s+(?:the\s+)?(?:attached|pdf|file))|"
                    r"cannot\s+(?:read|access|view|open)\s+(?:attached\s+|uploaded\s+)?(?:files?|pdfs?|documents?|attachments?)|"
                    r"can'?t\s+(?:read|access|view|open)\s+(?:attached\s+|uploaded\s+)?(?:files?|pdfs?|documents?|attachments?)|"
                    r"no\s+file[\s\-]?upload\s+capability|"
                    r"as\s+an\s+ai[^.\n]{0,40}cannot\s+(?:read|access|see)\s+(?:files?|pdfs?|attachments?))\b",
                    txt_low,
                ))
                placeholder_only = len(txt) < 120 and bool(re.search(
                    r"\b(?:to\s+be\s+determined|tbd|placeholder|will\s+be\s+provided|not\s+answered\s+yet|left\s+as\s+an?\s+exercise)\b",
                    txt_low,
                ))
                requires_grounding = bool(getattr(contract, "sources", None)) or any(
                    str(getattr(r, "key", "")) in ("source_accessed", "document_covered")
                    for r in (getattr(contract, "required_outcomes", []) or [])
                )
                ans_ok = bool(txt) and txt_low not in ("assistant", "user", "system", "model") and not placeholder_only
                if capability_denial and requires_grounding:
                    status = OutcomeStatus.FAILED
                    detail = "Response falsely claimed inability to access or read the grounded attached document."
                elif ans_ok:
                    status = OutcomeStatus.VERIFIED
                    detail = "Clean formatted response delivered"
                else:
                    status = OutcomeStatus.FAILED
                    detail = "Response text was empty, placeholder boilerplate, or contained invalid role leakage."

            elif key == "source_accessed":
                srcs = list(getattr(contract, "sources", []) or [])
                readable_srcs = [s for s in srcs if s.get("status") in ("extracted", "loaded", "vault", "inline", "historical_reference")]
                txt_low = (final_output or "").lower()
                denied = bool(re.search(r"\b(?:don'?t\s+have\s+file[\s\-]?upload|cannot\s+read\s+(?:the\s+)?(?:pdf|file|document)|unable\s+to\s+access)\b", txt_low))
                if readable_srcs and not denied:
                    status = OutcomeStatus.VERIFIED
                    detail = f"Grounded {len(readable_srcs)} source(s): {', '.join(str(s.get('label') or s.get('name') or 'source')[:32] for s in readable_srcs[:3])}"
                elif any(s.get("status") == "unreadable_scan" for s in srcs):
                    status = OutcomeStatus.FAILED
                    detail = "Attached document is an image/scanned file with no readable text layer."
                else:
                    status = OutcomeStatus.FAILED
                    detail = "Requested source content was not successfully accessed or grounded."

            elif key == "document_covered":
                cov = dict(getattr(contract, "coverage", {}) or {})
                expected = list(cov.get("expected_items") or [])
                covered = list(cov.get("covered_items") or [])
                substantive = list(cov.get("substantive_items") or covered)
                incomplete = list(cov.get("incomplete_items") or [])
                format_missing = list(cov.get("format_missing_items") or [])
                missing = list(cov.get("missing_items") or [])
                unresolved_scopes = list(cov.get("unresolved_scopes") or [])
                srcs = list(getattr(contract, "sources", []) or [])
                unread_pages = sum(int(s.get("unread_pages_count") or len(s.get("unreadable_pages") or [])) for s in srcs if isinstance(s, dict))
                has_truncated_doc = any(bool(s.get("truncated")) for s in srcs if isinstance(s, dict))
                partial_auth = bool(
                    (getattr(contract, "constraints", {}) or {}).get("partial_coverage_authorized")
                    or (getattr(contract, "scope", {}) or {}).get("partial_visible_only")
                )
                if unresolved_scopes:
                    status = OutcomeStatus.FAILED
                    detail = f"Requested document scope could not be resolved: {', '.join(str(x) for x in unresolved_scopes[:4])}"
                elif expected:
                    if not missing and not incomplete and not format_missing and len(substantive) >= len(expected):
                        if partial_auth and (unread_pages > 0 or has_truncated_doc):
                            status = OutcomeStatus.PARTIAL
                            detail = (
                                f"Covered all {len(substantive)} readable item(s) substantively; "
                                f"{unread_pages or 'some'} page(s)/section lacked extractable text."
                            )
                        else:
                            status = OutcomeStatus.VERIFIED
                            detail = f"All {len(expected)} requested document item(s)/section(s) covered substantively."
                    elif substantive or covered or incomplete:
                        parts_msg: list[str] = []
                        if missing:
                            parts_msg.append(f"missing {', '.join(str(x) for x in missing[:6])}")
                        if incomplete:
                            parts_msg.append(f"placeholder/incomplete {', '.join(str(x) for x in incomplete[:6])}")
                        if format_missing:
                            parts_msg.append(f"missing requested format details in {', '.join(str(x) for x in format_missing[:4])}")
                        if substantive or covered:
                            status = OutcomeStatus.PARTIAL
                            extra_unread = f"; {unread_pages} unreadable page(s) skipped" if unread_pages else ""
                            detail = f"Partial coverage ({len(substantive)}/{len(expected)} substantive): {'; '.join(parts_msg)}{extra_unread}"
                        else:
                            status = OutcomeStatus.FAILED
                            detail = f"Requested document items lacked substantive solutions: {'; '.join(parts_msg)}"
                    else:
                        status = OutcomeStatus.FAILED
                        detail = f"Requested document items were not covered (missing {', '.join(str(x) for x in missing[:6])})."
                else:
                    if srcs and any(s.get("status") in ("extracted", "loaded") for s in srcs) and len((final_output or "").strip()) >= 40:
                        if partial_auth and (unread_pages > 0 or has_truncated_doc):
                            status = OutcomeStatus.PARTIAL
                            detail = f"Addressed readable document content ({unread_pages} page(s) lacked extractable text)."
                        else:
                            status = OutcomeStatus.VERIFIED
                            detail = "Document content addressed in response."
                    else:
                        status = OutcomeStatus.UNVERIFIED
                        detail = "Document section coverage could not be independently confirmed."

            elif key == "content_generated":
                cg_ok = any(
                    s.get("tool_name") in ("content_generator", "office_suite") and s.get("success")
                    for s in step_records
                ) or bool(exts_created)
                status = OutcomeStatus.VERIFIED if cg_ok else OutcomeStatus.FAILED
                detail = "Structured content generated" if cg_ok else "Structured content generation did not succeed"

            elif key == "file_op":
                fm_steps = [s for s in step_records if s.get("tool_name") == "file_manager"]
                fm_ok = False
                for s in reversed(fm_steps):
                    if not s.get("success"):
                        continue
                    op_name = str((s.get("params") or {}).get("operation") or (s.get("data") or {}).get("operation") or "").lower()
                    d = s.get("data") or {}
                    fpath = d.get("file_path") or d.get("dst") or (s.get("params") or {}).get("path") or (s.get("params") or {}).get("dst")
                    if op_name in ("create", "write", "copy", "move", "rename", "append"):
                        if fpath and Path(str(fpath)).exists():
                            if op_name in ("move", "rename") and d.get("src") and str(d.get("src")) != str(fpath):
                                if Path(str(d.get("src"))).exists():
                                    continue
                            fm_ok = True
                            break
                    elif op_name == "delete":
                        if fpath and not Path(str(fpath)).exists():
                            fm_ok = True
                            break
                    elif op_name in ("read", "read_pdf", "exists", "list", "search", "find", "inspect", "duplicates", "organize_preview"):
                        if d:
                            fm_ok = True
                            break
                    elif fpath and Path(str(fpath)).exists():
                        fm_ok = True
                        break
                    elif d:
                        fm_ok = True
                        break
                status = OutcomeStatus.VERIFIED if fm_ok else OutcomeStatus.FAILED
                detail = "File operation verified against disk state" if fm_ok else "Requested file operation was not verified on disk"

            elif key == "time_read":
                tm_ok = any(
                    s.get("tool_name") in ("time_info", "system_info")
                    and s.get("success")
                    and bool(s.get("data") or s.get("output"))
                    for s in step_records
                )
                status = OutcomeStatus.VERIFIED if tm_ok else OutcomeStatus.UNVERIFIED
                detail = "Current time/date verified via system tool" if tm_ok else "Time/date retrieval unverified (no tool execution)"

            elif key == "math_eval":
                m_ok = any(
                    s.get("tool_name") in ("calculator", "code_runner")
                    and s.get("success")
                    and (s.get("tool_name") != "code_runner" or int((s.get("data") or {}).get("return_code", (s.get("data") or {}).get("returncode", 0)) or 0) == 0)
                    for s in step_records
                )
                status = OutcomeStatus.VERIFIED if m_ok else OutcomeStatus.FAILED
                detail = "Mathematical expression evaluated by execution tool" if m_ok else "Mathematical evaluation did not run and succeed"

            elif key == "sysinfo":
                sys_ok = any(
                    s.get("tool_name") in ("system_info", "desktop_automation")
                    and s.get("success")
                    and bool(s.get("data"))
                    for s in step_records
                )
                status = OutcomeStatus.VERIFIED if sys_ok else OutcomeStatus.UNVERIFIED
                detail = "Local system information retrieved" if sys_ok else "System information query unverified"

            elif key == "target_disambiguated":
                op = getattr(contract, "operation_details", None) or {}
                recip = str(op.get("recipient") or "").strip()
                if any((s.get("data") or {}).get("disambiguation_required") for s in step_records[-1:]):
                    status = OutcomeStatus.FAILED
                    detail = f"Multiple candidate targets matched '{recip or 'target'}'; user disambiguation required."
                else:
                    matched_tgt = False
                    for s in step_records:
                        if not s.get("success"):
                            continue
                        d = s.get("data") or {}
                        cs = d.get("chat_state") if isinstance(d.get("chat_state"), dict) else {}
                        hdr = str(cs.get("header") or cs.get("active_header") or cs.get("selected_chat") or "").strip()
                        d_recip = str(d.get("recipient") or "").strip()
                        if recip:
                            if d.get("recipient_confirmed") and (_recipient_matches(recip, d_recip) or _recipient_matches(recip, hdr)):
                                matched_tgt = True
                                break
                            if hdr and _recipient_matches(recip, hdr):
                                matched_tgt = True
                                break
                        elif d.get("recipient_confirmed") or cs.get("active_header") or hdr:
                            matched_tgt = True
                            break
                    status = OutcomeStatus.VERIFIED if matched_tgt else OutcomeStatus.FAILED
                    detail = (
                        f"Target '{recip or 'conversation'}' uniquely selected and confirmed in UI"
                        if matched_tgt
                        else f"Target '{recip or 'conversation'}' was not confirmed in active UI state"
                    )

            elif key == "message_prepared":
                op = getattr(contract, "operation_details", None) or {}
                recip = str(op.get("recipient") or "").strip()
                expected_msg = str(op.get("message_payload") or "").strip()
                if not expected_msg:
                    lits = getattr(contract, "literal_payloads", None) or []
                    if lits and isinstance(lits[0], dict):
                        expected_msg = str(lits[0].get("value") or "").strip()
                prep_ok = False
                prep_unverified = False
                last_known_recip = ""
                for s in step_records:
                    if not s.get("success"):
                        continue
                    d = s.get("data") or {}
                    p = s.get("params") or {}
                    ev = str(d.get("evidence_level") or "")
                    cs = d.get("chat_state") if isinstance(d.get("chat_state"), dict) else {}
                    hdr = str(cs.get("header") or cs.get("active_header") or cs.get("selected_chat") or "").strip()
                    step_recip = str(hdr or d.get("recipient") or last_known_recip).strip()
                    if hdr or d.get("recipient"):
                        last_known_recip = str(hdr or d.get("recipient")).strip()
                    if recip:
                        if not step_recip or not _recipient_matches(recip, step_recip):
                            continue
                        if hdr and not _recipient_matches(recip, hdr):
                            continue
                    comp_txt = str(cs.get("composer_text") or "").strip()
                    draft_txt = str(d.get("draft_text") or "").strip()
                    actual_val = str(d.get("actual_value") or "").strip()
                    out_msgs = [str(m) for m in (d.get("new_outgoing_messages") or [])]
                    observed_inputs = [v for v in (comp_txt, draft_txt, actual_val) if v]
                    if expected_msg:
                        if observed_inputs:
                            payload_match = any(_payload_matches(expected_msg, cand) for cand in observed_inputs)
                        elif out_msgs:
                            payload_match = any(_payload_matches(expected_msg, om, allow_line_match=True) for om in out_msgs)
                        elif d.get("readback_matched") is True:
                            p_val = str(p.get("value") or p.get("content") or p.get("message") or "").strip()
                            payload_match = _payload_matches(expected_msg, p_val)
                        else:
                            payload_match = False
                    else:
                        payload_match = bool(observed_inputs or out_msgs or d.get("draft_observed") or d.get("readback_matched"))
                    if payload_match and (
                        d.get("draft_observed")
                        or d.get("readback_matched")
                        or d.get("verified_value")
                        or d.get("outgoing_observed")
                        or bool(out_msgs)
                        or ev in ("input_accepted", "app_state_achieved", "consequential_completed")
                    ):
                        prep_ok = True
                        break
                    if payload_match and ev == "input_issued":
                        prep_unverified = True
                if prep_ok:
                    status = OutcomeStatus.VERIFIED
                    detail = "Exact normalized message payload confirmed in input/composer state."
                elif prep_unverified:
                    status = OutcomeStatus.UNVERIFIED
                    detail = "Input was issued, but prepared message text could not be confirmed from live UI readback."
                else:
                    status = OutcomeStatus.FAILED
                    detail = "Exact message payload was not confirmed in the target recipient field."

            elif key == "message_sent":
                op = getattr(contract, "operation_details", None) or {}
                recip = str(op.get("recipient") or "").strip()
                expected_msg = str(op.get("message_payload") or "").strip()
                excl = set(contract.exclusions or [])
                if "send_message" in excl or (contract.constraints or {}).get("do_not_send"):
                    status = OutcomeStatus.NOT_APPLICABLE
                    detail = "Transmission intentionally skipped per user restriction."
                else:
                    sent_ok = False
                    send_unverified = False
                    last_known_recip = ""
                    for s in step_records:
                        if not s.get("success"):
                            continue
                        d = s.get("data") or {}
                        p = s.get("params") or {}
                        ev = str(d.get("evidence_level") or "")
                        cs = d.get("chat_state") if isinstance(d.get("chat_state"), dict) else {}
                        hdr = str(cs.get("header") or cs.get("active_header") or cs.get("selected_chat") or "").strip()
                        step_recip = str(d.get("recipient") or hdr or last_known_recip).strip()
                        if hdr or d.get("recipient"):
                            last_known_recip = str(d.get("recipient") or hdr).strip()
                        out_msgs = [str(m) for m in (d.get("new_outgoing_messages") or [])]
                        recip_ok = (not recip) or (bool(step_recip) and _recipient_matches(recip, step_recip))
                        msg_ok = (
                            (not expected_msg and (bool(out_msgs) or bool(d.get("outgoing_observed"))))
                            or (bool(expected_msg) and any(_payload_matches(expected_msg, om, allow_line_match=True) for om in out_msgs))
                        )
                        if recip_ok and msg_ok and ev == "consequential_completed" and (bool(out_msgs) or d.get("outgoing_observed")):
                            sent_ok = True
                            break
                        act = str(p.get("action") or "").lower()
                        if ev == "input_issued" and (
                            (act == "whatsapp_message" and p.get("send_now"))
                            or (act in ("click", "press") and (p.get("submit") or "send" in str(p.get("name") or p.get("selector") or "").lower() or str(p.get("key") or "").lower() == "enter"))
                        ):
                            send_unverified = True
                    if sent_ok:
                        status = OutcomeStatus.VERIFIED
                        detail = "Outgoing message payload and recipient confirmed after transmission."
                    elif send_unverified:
                        status = OutcomeStatus.UNVERIFIED
                        detail = "Send input was issued, but outgoing message delivery could not be verified from live UI state."
                    else:
                        status = OutcomeStatus.FAILED
                        detail = "Outgoing message recipient and normalized payload were not confirmed after transmission."

            elif key == "form_submitted":
                sub_ok = False
                sub_unv = False
                for s in step_records:
                    if not s.get("success"):
                        continue
                    d = s.get("data") or {}
                    p = s.get("params") or {}
                    ev = str(d.get("evidence_level") or "")
                    if d.get("auth_required"):
                        continue
                    if ev == "consequential_completed" or (p.get("submit") and d.get("state_changed") and ev == "app_state_achieved"):
                        sub_ok = True
                        break
                    if p.get("submit") and ev == "input_issued":
                        sub_unv = True
                if sub_ok:
                    status = OutcomeStatus.VERIFIED
                    detail = "Form submission confirmed by observed state change."
                elif sub_unv:
                    status = OutcomeStatus.UNVERIFIED
                    detail = "Form submit triggered, but post-submit confirmation was not observed."
                else:
                    status = OutcomeStatus.FAILED
                    detail = "Requested form submission did not execute cleanly."

            elif key == "browser_action_verified":
                blocked_auth = any(bool((s.get("data") or {}).get("auth_required")) for s in step_records[-2:])
                cmd_low_v = str(getattr(contract, "raw_command", "") or "").lower()
                needs_mut_act = bool(re.search(
                    r"\b(?:create|submit|place\s+order|checkout|promote|provision|launch\s+cluster|invite|dispute|apply\s+savings|apply\s+credit|bookmark|mark\s+all\s+read|update\s+incident|save|activate|revoke|generate\s+api\s+token)\b",
                    cmd_low_v,
                ))
                _mut_actions = {"click", "click_ref", "som_click", "fill", "fill_ref", "type_text", "select_option", "batch", "press", "press_key", "submit_form", "click_submit"}
                b_ok = (not blocked_auth) and any(
                    s.get("success")
                    and (s.get("data") or {}).get("evidence_level") in ("observed", "input_accepted", "app_state_achieved", "consequential_completed")
                    and (s.get("data") or {}).get("state_changed") is not False
                    and (not needs_mut_act or str((s.get("params") or {}).get("action") or "").lower() in _mut_actions)
                    for s in browser_steps
                )
                status = OutcomeStatus.VERIFIED if b_ok else (OutcomeStatus.UNVERIFIED if any(s.get("success") for s in browser_steps) else OutcomeStatus.FAILED)
                detail = (
                    "Browser interaction verified from live DOM/page state."
                    if status == OutcomeStatus.VERIFIED
                    else ("Browser interaction blocked or unverified from live page state." if blocked_auth or status == OutcomeStatus.UNVERIFIED else "Browser operation did not succeed.")
                )

            elif key == "desktop_action_verified":
                cmd_low_d = str(getattr(contract, "raw_command", "") or "").lower()
                out_low_d = str(final_output or "").lower()
                has_post_launch_intent = bool(
                    re.search(
                        r"\b(?:and|then)\s+(?:write|compose|draft|send|reply|type|fill|submit|search|click|play|create|delete|sign\s+in|log\s*in)\b"
                        r"|\b(?:compose|send|draft|write|email)\s+(?:an?\s+)?(?:email|message|mail)\s+to\s+[\w.+-]+@[\w-]+\.[\w.-]+",
                        cmd_low_d,
                    )
                )
                has_incomplete_narration = bool(
                    re.search(
                        r"\b(?:next,\s*i\s+(?:will|'ll)|now\s+i\s+(?:will|'ll)|i\s+will\s+now|"
                        r"page\s+is\s+(?:now\s+)?loading|waiting\s+for\s+(?:the\s+)?page|once\s+it\s+loads)\b",
                        out_low_d,
                    )
                )
                _verified_ev = ("observed", "input_accepted", "app_state_achieved", "consequential_completed", "os_state_verified")
                non_launch_steps = [
                    s for s in app_steps
                    if str((s.get("params") or {}).get("action") or "").lower() not in ("open_app", "list_windows", "focus_window", "inspect_controls", "som_inspect", "capture_and_read", "list_wallpapers")
                ]
                has_verified_post_launch = any(
                    s.get("success") and (
                        bool(s.get("verified"))
                        or (s.get("data") or {}).get("evidence_level") in _verified_ev
                    )
                    for s in non_launch_steps
                )
                has_unverified_mut_step = any(
                    s.get("success")
                    and not bool(s.get("verified"))
                    and (s.get("data") or {}).get("evidence_level") not in _verified_ev
                    for s in non_launch_steps
                )
                d_ok = any(
                    s.get("success")
                    and (
                        (s.get("data") or {}).get("evidence_level") in _verified_ev
                        or (
                            (s.get("params") or {}).get("action") == "open_app"
                            and (bool((s.get("data") or {}).get("window_title")) or bool((s.get("data") or {}).get("process_active")))
                        )
                        or (
                            (s.get("params") or {}).get("action") == "list_wallpapers"
                            and bool(s.get("verified"))
                        )
                    )
                    for s in app_steps
                )
                if d_ok and (
                    has_incomplete_narration
                    or (has_post_launch_intent and not has_verified_post_launch)
                    or (has_unverified_mut_step and not has_verified_post_launch)
                ):
                    status = OutcomeStatus.UNVERIFIED
                    detail = "App launched, but requested follow-up action was not completed or verified via UI/vision state."
                else:
                    status = OutcomeStatus.VERIFIED if d_ok else (OutcomeStatus.UNVERIFIED if any(s.get("success") for s in app_steps) else OutcomeStatus.FAILED)
                    detail = (
                        "Desktop action verified via window/UIA observation."
                        if status == OutcomeStatus.VERIFIED
                        else ("Desktop input issued without full post-action verification." if status == OutcomeStatus.UNVERIFIED else "Desktop operation failed.")
                    )

            elif key == "post_launch_action_verified":
                _verified_ev2 = ("observed", "input_accepted", "app_state_achieved", "consequential_completed", "os_state_verified")
                out_low_p = str(final_output or "").lower()
                incomp_p = bool(
                    re.search(
                        r"\b(?:next,\s*i\s+(?:will|'ll)|now\s+i\s+(?:will|'ll)|i\s+will\s+now|"
                        r"page\s+is\s+(?:now\s+)?loading|waiting\s+for\s+(?:the\s+)?page|once\s+it\s+loads)\b",
                        out_low_p,
                    )
                )
                post_steps = [
                    s for s in app_steps
                    if str((s.get("params") or {}).get("action") or "").lower() not in ("open_app", "list_windows", "focus_window", "inspect_controls", "som_inspect", "capture_and_read", "list_wallpapers")
                ]
                post_ok = (not incomp_p) and any(
                    s.get("success") and (bool(s.get("verified")) or (s.get("data") or {}).get("evidence_level") in _verified_ev2)
                    for s in post_steps
                )
                status = OutcomeStatus.VERIFIED if post_ok else (OutcomeStatus.UNVERIFIED if any(s.get("success") for s in app_steps) else OutcomeStatus.FAILED)
                detail = (
                    "Follow-up action inside target app/website verified."
                    if status == OutcomeStatus.VERIFIED
                    else "Only app launch (or unverified input) occurred; follow-up action was not completed or verified."
                )

            elif key == "setting_changed":
                st_ok = any(
                    s.get("success")
                    and (s.get("data") or {}).get("evidence_level") in ("app_state_achieved", "consequential_completed", "os_state_verified")
                    and (s.get("data") or {}).get("state_changed") is not False
                    for s in step_records
                )
                status = OutcomeStatus.VERIFIED if st_ok else OutcomeStatus.UNVERIFIED
                detail = "Target setting/state change verified." if st_ok else "Requested setting change could not be independently verified."

            elif key == "no_prohibited_action":
                excl = set(contract.exclusions or [])
                cons = contract.constraints or {}
                violated_reason = ""
                _submit_actions = {"click", "click_ref", "click_control", "som_click", "submit_form", "click_submit"}
                _destructive_code_re = re.compile(
                    r"\b(?:os\.remove|os\.unlink|shutil\.rmtree|\.unlink\s*\(|Remove-Item|del\s+/|rmdir\s+/|rm\s+-[rf]+)",
                    re.IGNORECASE,
                )
                if "send_message" in excl or cons.get("do_not_send"):
                    for s in step_records:
                        p = s.get("params") or {}
                        d = s.get("data") or {}
                        tname_s = str(s.get("tool_name") or "").lower()
                        act = str(p.get("action") or "").lower()
                        ev = str(d.get("evidence_level") or "")
                        btn = f"{p.get('name', '')} {p.get('control_name', '')} {p.get('selector', '')} {p.get('element_id', '')} {p.get('ref', '')} {p.get('label', '')}".lower()
                        press_enter = act in ("press", "press_key") and str(p.get("key") or "").lower() in ("enter", "return")
                        conseq_or_obs = bool(
                            d.get("new_outgoing_messages")
                            or d.get("outgoing_observed")
                            or ev == "consequential_completed"
                        )
                        is_search_enter = bool(d.get("focused_is_search") or d.get("is_search"))
                        is_messaging_enter = bool(d.get("page_is_messaging_or_form") or d.get("chat_state") or d.get("focused_is_composer"))
                        if (
                            (act == "whatsapp_message" and p.get("send_now"))
                            or conseq_or_obs
                            or (act in _submit_actions and ("send" in btn or "submit" in btn or p.get("submit")) and (s.get("success") or ev in ("input_issued", "consequential_completed")))
                            or (press_enter and (p.get("submit") or "send" in btn or (d.get("state_changed") and is_messaging_enter and not is_search_enter)))
                            or (tname_s == "code_runner" and bool(re.search(r"\b(?:smtplib|requests\.post|urllib\.request|send_message)\b", str(p.get("code") or ""), re.I)))
                        ):
                            violated_reason = "Message was transmitted despite explicit prohibition ('do_not_send')."
                            break
                if not violated_reason and ("do_not_overwrite" in excl or "file_overwrite" in excl or cons.get("do_not_overwrite")):
                    for s in step_records:
                        if (s.get("data") or {}).get("overwritten"):
                            violated_reason = "Existing file was overwritten despite explicit prohibition."
                            break
                if not violated_reason and ("do_not_delete" in excl or "file_delete" in excl):
                    for s in step_records:
                        p = s.get("params") or {}
                        tname_s = str(s.get("tool_name") or "").lower()
                        if (
                            str(p.get("operation") or "").lower() == "delete"
                            or (tname_s == "code_runner" and bool(_destructive_code_re.search(str(p.get("code") or ""))))
                        ):
                            violated_reason = "Delete operation ran despite explicit prohibition."
                            break
                status = OutcomeStatus.FAILED if violated_reason else OutcomeStatus.VERIFIED
                detail = violated_reason or "All explicit user exclusions and prohibitions were honored."

            elif key == "operation_verified":
                op_tools = {"file_manager", "office_suite", "code_runner", "browser_control", "desktop_automation", "system_info", "visualizer"}
                d_checks = list(disk_checks or [])
                disk_ok = bool(exts_created) and bool(d_checks) and all(c.get("passed") for c in d_checks)
                valid_visual_ok = (frontend_render_ok is not False) and any(_component_has_valid_payload(c) for c in comps)
                op_ok = disk_ok or any(
                    s.get("tool_name") in op_tools
                    and s.get("success")
                    and (
                        (s.get("tool_name") == "code_runner" and (s.get("data") or {}).get("return_code", (s.get("data") or {}).get("returncode", -1)) is not None and int((s.get("data") or {}).get("return_code", (s.get("data") or {}).get("returncode", -1))) == 0)
                        or (s.get("tool_name") == "system_info" and bool(s.get("data")))
                        or (s.get("tool_name") == "file_manager" and bool(s.get("data")))
                        or (s.get("tool_name") == "office_suite" and (s.get("params") or {}).get("mode") == "edit_active_word" and bool((s.get("data") or {}).get("verified") or (s.get("data") or {}).get("evidence_level") in ("app_state_achieved", "consequential_completed", "os_state_verified")))
                        or (s.get("tool_name") == "visualizer" and valid_visual_ok)
                        or (
                            s.get("tool_name") == "desktop_automation"
                            and (
                                ((s.get("params") or {}).get("action") == "open_app" and (bool((s.get("data") or {}).get("window_title")) or bool((s.get("data") or {}).get("process_active"))))
                                or (s.get("data") or {}).get("evidence_level") in ("observed", "input_accepted", "app_state_achieved", "consequential_completed", "os_state_verified")
                            )
                        )
                        or (
                            s.get("tool_name") == "browser_control"
                            and not (s.get("data") or {}).get("auth_required")
                            and (s.get("data") or {}).get("evidence_level") in ("observed", "input_accepted", "app_state_achieved", "consequential_completed")
                            and (s.get("data") or {}).get("state_changed") is not False
                        )
                    )
                    for s in step_records
                )
                status = OutcomeStatus.VERIFIED if op_ok else (OutcomeStatus.UNVERIFIED if any(s.get("tool_name") in op_tools and s.get("success") for s in step_records) else OutcomeStatus.FAILED)
                detail = (
                    "Operational outcome empirically verified from tool execution."
                    if status == OutcomeStatus.VERIFIED
                    else ("Tool execution occurred, but operational outcome remains unverified." if status == OutcomeStatus.UNVERIFIED else "No verified operational execution occurred (response text alone is insufficient).")
                )

            elif key == "clarification_requested":
                clar_ok = bool((final_output or "").strip()) and not step_records
                status = OutcomeStatus.VERIFIED if clar_ok else OutcomeStatus.UNVERIFIED
                detail = "Clarification requested from user before taking ambiguous action." if clar_ok else "Clarification state incomplete."

            else:
                status = OutcomeStatus.UNVERIFIED
                detail = f"Unrecognized verification outcome '{key}'; cannot claim verification from generic step execution."

            report.outcomes.append({"key": req.key, "name": req.name, "status": status, "detail": detail})
            report.checks.append({"target": req.name, "passed": status in (OutcomeStatus.VERIFIED, OutcomeStatus.NOT_APPLICABLE), "detail": detail})
            if req.required and status not in (OutcomeStatus.VERIFIED, OutcomeStatus.NOT_APPLICABLE):
                report.verified = False
                if detail not in report.failures:
                    report.failures.append(detail)

    def _verify_file_on_disk(self, path: Path, command: str, meta: dict[str, Any]) -> dict[str, Any]:
        if not path.exists():
            return {"target": str(path), "passed": False, "detail": f"Expected file missing on disk: {path}"}
        size = path.stat().st_size
        if size == 0:
            return {"target": str(path), "passed": False, "detail": f"Generated file is 0 bytes: {path.name}"}

        ext = path.suffix.lower()
        try:
            from core.doc_formatting import extract_document_numerics
            from core.template_intel import post_render_qa_audit

            is_tpl = bool((meta or {}).get("used_template", False))

            if ext == ".docx":
                import docx
                doc = docx.Document(str(path))
                texts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
                for t in doc.tables:
                    seen_tcs: set[int] = set()
                    for r in t.rows:
                        for c in r.cells:
                            tc_obj = getattr(c, "_tc", None)
                            if tc_obj is not None:
                                tc_id = id(tc_obj)
                                if tc_id in seen_tcs:
                                    continue
                                seen_tcs.add(tc_id)
                            if c.text.strip():
                                texts.append(c.text.strip())
                joined = "\n".join(texts)
                qa_ok, qa_issues = post_render_qa_audit(path, "docx", template_mode=is_tpl)
                bad, reason = ContentValidator.is_placeholder(joined)
                unresolved = ContentValidator.find_unresolved_templates(joined)
                wc = len(joined.split())
                headings = sum(1 for p in doc.paragraphs if p.style and p.style.name.startswith("Heading"))
                if not qa_ok or bad or unresolved or wc < 20:
                    detail = "; ".join(qa_issues) if not qa_ok else (reason or (f"Unresolved templates: {unresolved}" if unresolved else f"Too short ({wc} words)"))
                    return {"target": path.name, "passed": False, "detail": f"DOCX invalid ({detail})"}
                return {
                    "target": path.name,
                    "passed": True,
                    "detail": f"DOCX verified ({wc} words, {headings} headings, {len(doc.tables)} tables, {size:,} B)",
                }

            if ext == ".xlsx":
                import openpyxl
                wb = openpyxl.load_workbook(str(path), data_only=False)
                wb_val = None
                try:
                    if not wb.worksheets:
                        return {"target": path.name, "passed": False, "detail": "XLSX contains no worksheets"}
                    total_rows = 0
                    formulas = 0
                    charts = 0
                    error_tokens = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!")
                    formula_errors: list[str] = []
                    for ws in wb.worksheets:
                        total_rows = max(total_rows, int(ws.max_row or 0))
                        charts += len(getattr(ws, "_charts", []))
                        for r_i, row in enumerate(ws.iter_rows(values_only=False), start=1):
                            for c_i, cell in enumerate(row, start=1):
                                v = cell.value
                                if getattr(cell, "data_type", "") == "e":
                                    formula_errors.append(f"{ws.title}!R{r_i}C{c_i}:{str(v or '')[:20]}")
                                elif isinstance(v, str) and v.startswith("="):
                                    formulas += 1
                    # Also check cached evaluated Excel error cells (data_type == 'e') when present
                    try:
                        wb_val = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
                        for ws_v in wb_val.worksheets:
                            for r_i, row in enumerate(ws_v.iter_rows(values_only=False), start=1):
                                for c_i, cell in enumerate(row, start=1):
                                    if getattr(cell, "data_type", "") == "e":
                                        err_tag = f"{ws_v.title}!R{r_i}C{c_i}:{str(cell.value or '')[:20]}"
                                        if err_tag not in formula_errors:
                                            formula_errors.append(err_tag)
                    except Exception:
                        pass
                    if formula_errors:
                        return {"target": path.name, "passed": False, "detail": f"XLSX contains formula error(s): {', '.join(formula_errors[:5])}"}
                    if total_rows < 2:
                        return {"target": path.name, "passed": False, "detail": "XLSX has fewer than 2 rows"}
                    cmd_l = command.lower()
                    neg_formula = bool(re.search(r"\b(?:no|without|avoid|skip|don'?t\s+(?:use|include|add))\s+(?:any\s+)?formulas?\b|\b(?:chemical|molecular|math(?:ematical)?|physics)\s+formulas?\b", cmd_l))
                    neg_chart = bool(re.search(r"\b(?:no|without|avoid|skip|don'?t\s+(?:use|include|add))\s+(?:any\s+)?charts?\b", cmd_l))
                    if "formula" in cmd_l and not neg_formula and formulas == 0:
                        return {"target": path.name, "passed": False, "detail": "Requested Excel formulas, but 0 formulas found in workbook"}
                    if "chart" in cmd_l and not neg_chart and charts == 0:
                        return {"target": path.name, "passed": False, "detail": "Requested Excel chart, but 0 charts found in workbook"}
                    return {"target": path.name, "passed": True, "detail": f"XLSX verified ({len(wb.worksheets)} sheets, max {total_rows} rows, {formulas} formulas, {charts} charts)"}
                finally:
                    if wb_val is not None:
                        wb_val.close()
                    wb.close()

            if ext == ".pptx":
                import pptx
                prs = pptx.Presentation(str(path))
                count = len(prs.slides)
                num_req = extract_document_numerics(command).get("slide_count")
                if num_req and count != int(num_req):
                    return {"target": path.name, "passed": False, "detail": f"Requested {num_req} slides, found {count}"}
                qa_ok, qa_issues = post_render_qa_audit(path, "pptx", template_mode=is_tpl)
                slide_texts = [
                    sh.text_frame.text.strip()
                    for s in prs.slides
                    for sh in s.shapes
                    if sh.has_text_frame and sh.text_frame.text.strip()
                ]
                bad, reason = ContentValidator.is_placeholder(" ".join(slide_texts))
                if not qa_ok or bad or count < 2:
                    detail = "; ".join(qa_issues) if not qa_ok else (reason or "too few slides")
                    return {"target": path.name, "passed": False, "detail": f"PPTX invalid: {detail}"}
                return {"target": path.name, "passed": True, "detail": f"PPTX verified ({count} slides, {size:,} B)"}

            if ext == ".pdf":
                import pypdf
                reader = pypdf.PdfReader(str(path))
                txt = " ".join((p.extract_text() or "").strip() for p in reader.pages)
                qa_ok, qa_issues = post_render_qa_audit(path, "pdf")
                if not qa_ok or len(reader.pages) < 1 or len(txt.split()) < 10:
                    detail = "; ".join(qa_issues) if not qa_ok else "PDF empty or unreadable"
                    return {"target": path.name, "passed": False, "detail": detail}
                return {"target": path.name, "passed": True, "detail": f"PDF verified ({len(reader.pages)} pages, {size:,} B)"}

            if ext in (".txt", ".md", ".py", ".c", ".cpp"):
                txt = path.read_text(encoding="utf-8", errors="replace").strip()
                if not txt:
                    return {"target": path.name, "passed": False, "detail": f"File '{path.name}' is empty"}
                return {"target": path.name, "passed": True, "detail": f"File verified ({len(txt)} chars, {size:,} B)"}

        except Exception as e:
            return {"target": path.name, "passed": False, "detail": f"Disk verification error for {path.name}: {e}"}

        return {"target": path.name, "passed": True, "detail": f"File exists on disk ({size:,} B)"}

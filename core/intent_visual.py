"""ARIA — Intent Visual Deliverable Classifier & Deterministic Canvas Detection (Phase 1 Modular)."""

from __future__ import annotations

import ast
import csv
import datetime
import operator
import re
from dataclasses import dataclass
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
    RouteConfidence,
    TaskContract,
    VISUAL_DELIVERABLE_TYPES,
    VisualizationFamily,
)
from core.intent_spans import (
    _BIN_OPS,
    _UNARY_OPS,
    safe_eval_math,
    _COMMON_FILE_EXTENSIONS,
    _COMMON_DOMAIN_TLDS,
    _PROTECTED_SPAN_RE,
    _classify_dotted_span,
    extract_protected_spans,
    mask_protected_spans,
    restore_protected_spans,
    normalize_informal_command,
    normalize_visual_terms,
    strip_visual_modifiers,
    _CONDITIONAL_VISUAL_RE,
    IntentDecision,
    DocumentRequestSpec,
)
from core.intent_routing import (
    _ACTION_VERBS_RE,
    _CHAT_PREFIX_RE,
    _SIMPLE_APP_OPEN_RE,
    _KNOWN_SIMPLE_APPS,
    _EXPLICIT_CODE_EXEC_RE,
    _EXPLICIT_WEB_MEDIA_RE,
    _TIME_RE,
    _SYSINFO_RE,
    _POLITE_OPENER_RE,
    _EXPLICIT_CODE_EXEC_STRICT_RE,
    _EDU_CODING_QA_RE,
    _CONSEQUENTIAL_FILE_OR_SYSTEM_RE,
    _EXPLANATORY_CLAUSE_RE,
    _NEGATION_LEAD_RE,
    _extract_clause_exclusions,
    _TYPO_NORMALIZATIONS,
    _apply_typo_replacements,
    _COMM_ACTION_RE,
    _UI_OPERATE_RE,
    _REVERSAL_ACTION_RE,
    _FILE_OPERATE_RE,
    _CONCEPTUAL_IDIOM_RE,
    analyze_command_semantics,
    _strip_polite_openers,
    _assess_routing_signals,
    _has_external_action_signal,
    classify_intent,
    _AMBIGUOUS_DOMAINS,
    detect_domain_ambiguity,
    _has_explicit_office_creation_intent,
    detect_document_request,
    _WINDOWS_RESERVED_NAMES,
    _FILENAME_FILLER,
    generate_smart_filename,
    _KNOWN_BROWSER_NAMES,
    _KNOWN_SERVICE_PATTERNS,
    extract_named_entities,
    _extract_recipient_candidate,
    _extract_operation_details,
    _ANAPHORIC_REF_RE,
    _UNDERSPECIFIED_VISUAL_RE,
    _NO_CODE_RE,
    _CODE_REQ_RE,
    _CODE_ONLY_LEAD_RE,
    _EXPLICIT_SUBJECT_HINT_RE,
    _extract_subject_from_turn,
    _TOPIC_ACTION_STRIP_RE,
    _ANAPHORIC_FOLLOWUP_TOKENS,
    _GENERIC_ANAPHORIC_HEAD_NOUNS,
    _NON_SUBJECT_DELIVERY_RE,
    _has_explicit_new_subject,
    resolve_contextual_topic,
)

_EXPLICIT_FLOWCHART_RE = re.compile(
    r"\b(?:flow\s*charts?|flow\s+diagrams?|process\s+flows?|workflow\s+diagrams?|decision\s+trees?|decision\s+flowcharts?|control\s+flow\s+diagrams?)\b",
    re.IGNORECASE,
)
_EXPLICIT_DONUT_RE = re.compile(r"\b(?:donut\s+(?:charts?|graphs?|diagrams?)|doughnut\s+(?:charts?|graphs?|diagrams?)|ring\s+charts?)\b", re.IGNORECASE)
_EXPLICIT_PIE_RE = re.compile(r"\b(?:pie\s+(?:charts?|graphs?|diagrams?)|circle\s+(?:charts?|graphs?))\b", re.IGNORECASE)
_EXPLICIT_HISTOGRAM_RE = re.compile(
    r"\b(?:histograms?|frequency\s+(?:distributions?|histograms?|charts?|graphs?)|bin(?:ned)?\s+(?:charts?|distributions?))\b",
    re.IGNORECASE,
)
_EXPLICIT_SCATTER_RE = re.compile(
    r"\b(?:scatter\s+(?:plots?|graphs?|charts?|diagrams?)|correlation\s+(?:plots?|graphs?|charts?)|x-?y\s+(?:scatter|plots?))\b",
    re.IGNORECASE,
)
_EXPLICIT_BAR_RE = re.compile(
    r"\b(?:bar\s+(?:charts?|graphs?|plots?|diagrams?)|barcharts?|column\s+(?:charts?|graphs?)|(?:grouped|stacked|horizontal|vertical)\s+bars?)\b",
    re.IGNORECASE,
)
_EXPLICIT_LINE_CHART_RE = re.compile(
    r"\b(?:line\s+charts?|time[\s\-]?series\s+(?:charts?|graphs?|plots?)|trend\s+(?:charts?|graphs?))\b",
    re.IGNORECASE,
)
_EXPLICIT_LINE_GRAPH_RE = re.compile(r"\bline\s+graphs?\b", re.IGNORECASE)
_PROBABILITY_DIST_RE = re.compile(
    r"(?:\b(?:probability\s+(?:distributions?|density(?:\s+function)?)|cumulative\s+distribution(?:\s+function)?|"
    r"bell\s+curves?|normal\s+distribution|gaussian\s+(?:distribution|curve)|standard\s+normal|"
    r"z[\s\-]?distribution|student'?s?\s+t[\s\-]?distribution|chi[\s\-]?square\s+distribution|"
    r"poisson\s+distribution|binomial\s+distribution|exponential\s+distribution|probability\s+mass\s+function)\b|"
    r"(?<!\.)\b(?:pdf|cdf)\s+(?:of|for)\s+(?:a\s+|an\s+|the\s+)?(?:normal|gaussian|exponential|poisson|binomial|uniform|standard|random|distribution)\b)",
    re.IGNORECASE,
)
_EXPLICIT_STRUCT_DIAGRAM_RE = re.compile(
    r"\b(?:architecture\s+diagrams?|block\s+diagrams?|system\s+diagrams?|pipeline\s+diagrams?|datapath|"
    r"memory\s+hierarchy|cache\s+mapping|network\s+(?:topology|diagram)|er\s+diagram|entity[\s\-]?relationship|"
    r"state\s+diagram|sequence\s+diagram|hierarchy\s+diagram|org(?:anization(?:al)?)?\s+chart|"
    r"tree\s+(?:diagram|structure)|binary\s+search\s+tree|\bbst\b|avl\s+tree|linked\s+list|hash\s+table)\b",
    re.IGNORECASE,
)
_EMPIRICAL_DATA_CUE_RE = re.compile(
    r"\b(?:gdp|economic\s+growth|inflation|unemployment|population|revenue|sales|profits?|income|expenses?|"
    r"market\s+share|budget|spending|exports?|imports?|trade\s+balance|growth\s+rates?|statistics|dataset|"
    r"survey|census|quarterly|annual\s+rates?|by\s+(?:country|year|region|quarter|month|category|sector|department))\b",
    re.IGNORECASE,
)
_ILLUSTRATIVE_EXAMPLE_RE = re.compile(
    r"\b(?:illustrative|hypothetical|sample\s+data|example\s+data|for\s+example|mock\s+data|dummy\s+data|"
    r"with\s+(?:an?\s+)?example|demonstration\s+data)\b",
    re.IGNORECASE,
)


_PROSE_AFTER_NUM_RE = re.compile(
    r"^\s*-?\d+(?:\.\d+)?\s+(?:trials?|samples?|steps?|points?|bins?|harmonics?|seconds?|minutes?|hours?|days?|percent|items?|cleanly|briefly|on|over|in|for|with|using|and|to)\b",
    re.IGNORECASE,
)


def _has_explicit_math_formula(cmd: str) -> bool:
    """True when the prompt supplies a concrete algebraic formula, function call, or equation."""
    s = (cmd or "").strip()
    if re.search(
        r"\b(?:sin|cos|tan|asin|acos|atan|sinh|cosh|tanh|exp|log|ln|sqrt|abs|sinc|normpdf|normal_cdf|exponential_pdf|exponential_cdf|poisson_pmf|poisson_cdf|binomial_pmf|binomial_cdf|geometric_pmf|geometric_cdf)\s*\([^()]+\)",
        s,
        re.IGNORECASE,
    ):
        return True
    if re.search(r"[A-Za-z_]\w*\s*\(\s*[A-Za-z_]\w*\s*\)\s*=", s):
        return True
    m_assign = re.search(r"\b(?:[yYfFgGhHpPvVsS]|[A-Za-z_]\w*\s*\([^)]*\))\s*=\s*([^\n,;]{2,80})", s)
    if m_assign:
        rhs = re.split(
            r"\s+(?:from|over|between|where|cleanly|briefly|on\s+(?:an?|the)\b|with\s+(?:sliders?|parameters?)|and\s+(?:explain|show|plot|[A-Za-z_]\w*\s*=))\b",
            m_assign.group(1).strip(),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        # Reject parameter assignments followed by English nouns/prose like "p = 0.4 cleanly..." or "n = 20 trials"
        if _PROSE_AFTER_NUM_RE.match(rhs) or re.fullmatch(r"-?\d+(?:\.\d+)?", rhs):
            rhs = ""
        pair_cnt = len(re.findall(r"\b[A-Za-z0-9_]+\s*=\s*-?\d+(?:\.\d+)?(?:\s*%?)(?=\s*(?:[,;\n]|$|\s+(?:trials?|and|with|for)\b))", s, re.I))
        if rhs and pair_cnt < 2 and re.search(r"[\^*/]|(?:\S\s*[\+\-]\s*\S)|\(", rhs):
            return True
    if re.search(r"[a-zA-Z]\s*\^\s*[-+]?\d|\d+\s*\*?\s*[a-zA-Z]\s*[\+\-\^]", s):
        return True
    return False


def _detect_explicit_chart_type(cmd: str) -> tuple[str, str]:
    """Return (exact_component_type, visualization_family) when user explicitly requests a chart/flowchart subtype."""
    low = (cmd or "").lower()
    if _EXPLICIT_FLOWCHART_RE.search(low):
        return "flowchart", VisualizationFamily.PROCESS_FLOWCHART
    if _EXPLICIT_DONUT_RE.search(low):
        return "donut_chart", VisualizationFamily.PROPORTIONAL_BREAKDOWN
    if _EXPLICIT_PIE_RE.search(low):
        return "pie_chart", VisualizationFamily.PROPORTIONAL_BREAKDOWN
    if _EXPLICIT_HISTOGRAM_RE.search(low):
        return "histogram", VisualizationFamily.FREQUENCY_DISTRIBUTION
    if _EXPLICIT_SCATTER_RE.search(low):
        return "scatter_plot", VisualizationFamily.CORRELATION_SCATTER
    if _EXPLICIT_BAR_RE.search(low):
        return "bar_chart", VisualizationFamily.CATEGORICAL_COMPARISON
    if _EXPLICIT_LINE_CHART_RE.search(low):
        return "line_chart", VisualizationFamily.TIME_SERIES
    if _EXPLICIT_LINE_GRAPH_RE.search(low) and not _has_explicit_math_formula(cmd):
        return "line_chart", VisualizationFamily.TIME_SERIES
    return "", ""


def _extract_inline_dataset(cmd: str) -> dict[str, Any] | None:
    """
    Deterministically extract user-supplied tabular/categorical/scatter pairs from prompt text
    without misinterpreting prose numbers or algebraic equations.
    Returns {"labels": [...], "values": [...], "points": [...], "unit": str} or None.
    """
    text = (cmd or "").strip()
    if not text or _has_explicit_math_formula(text):
        return None

    # 0. Markdown 2-column or multi-column numeric table (e.g. "| Category | Value |\n|---|---|\n| Auth | 14 |")
    md_rows: list[list[str]] = []
    for raw_ln in text.splitlines():
        st = raw_ln.strip()
        if st.startswith("|") and st.endswith("|") and "|" in st[1:-1]:
            cells = [c.strip() for c in st.strip("|").split("|")]
            if cells and not all(re.fullmatch(r"[:\-\s]+", c or "-") for c in cells):
                md_rows.append(cells)
    if len(md_rows) >= 3 and len(md_rows[0]) >= 2:
        hdr_cells = md_rows[0]
        data_rows = md_rows[1:]
        num_re = re.compile(r"^([\$₹€£])?\s*(-?\d+(?:,\d{3})*(?:\.\d+)?)\s*(%|GW|MW|kW|USD|EUR|INR|ms|s|m)?$", re.IGNORECASE)
        parsed_lbls: list[str] = []
        parsed_vals: list[float] = []
        parsed_units: list[str] = []
        for r in data_rows[:60]:
            if len(r) < 2:
                continue
            nm = num_re.match(r[1].strip())
            if nm and r[0]:
                parsed_lbls.append(r[0][:60])
                parsed_vals.append(float(nm.group(2).replace(",", "")))
                u = (nm.group(1) or nm.group(3) or "").strip()
                if u:
                    parsed_units.append(u)
        if len(parsed_lbls) >= 2 and len(parsed_lbls) == len(parsed_vals):
            unit = parsed_units[0] if parsed_units and len(set(parsed_units)) == 1 else ""
            out_tbl: dict[str, Any] = {
                "labels": parsed_lbls,
                "values": parsed_vals,
                "points": [],
                "unit": unit,
                "ordered": True,
                "x_label": hdr_cells[0][:40],
                "y_label": hdr_cells[1][:40],
            }
            if len(hdr_cells) >= 3:
                extra_series: list[dict[str, Any]] = [{"name": hdr_cells[1][:40], "values": parsed_vals}]
                for ci in range(2, min(len(hdr_cells), 6)):
                    col_vals: list[float] = []
                    for r in data_rows[:60]:
                        nm_c = num_re.match(r[ci].strip()) if ci < len(r) else None
                        if nm_c:
                            col_vals.append(float(nm_c.group(2).replace(",", "")))
                    if len(col_vals) == len(parsed_lbls):
                        extra_series.append({"name": hdr_cells[ci][:40], "values": col_vals})
                if len(extra_series) >= 2:
                    out_tbl["series"] = extra_series
            return out_tbl

    # 1. Explicit scatter coordinate tuples: (x1, y1), (x2, y2), ...
    tuples = re.findall(r"\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)", text)
    if len(tuples) >= 2:
        pts = [{"x": float(a), "y": float(b)} for a, b in tuples[:60]]
        return {"labels": [], "values": [], "points": pts, "unit": "", "ordered": True}

    # Focus on data segment after leading request intro colon if that intro isn't itself a Label: Number pair
    data_text = text
    first_colon = text.find(":")
    if first_colon > 0:
        after_first = text[first_colon + 1 :].strip()
        if after_first and not re.match(r"^[\$₹€£+-]?\s*\d", after_first):
            data_text = after_first

    # 2. Label: Value or Label = Value pairs (supports years like 2021: 3.4%, currency $1,200, negative values, Unicode/Devanagari labels, and missing values N/A|null|none)
    # Require explicit chart/data context OR structured delimiter (:|=) OR currency/unit/% OR >=3 items so prose like "Today is 5 and tomorrow is 6" never fabricates a dataset.
    pair_re = re.compile(
        r"""(?:^|[,;\n•\-]\s*|\band\s+)["']?([^\W\d_][\w\u0900-\u097F _\-&./()]{0,90}?|\d{4})["']?\s*(:|=|\bis\b)\s*([\$₹€£])?\s*(-?\d+(?:,\d{3})*(?:\.\d+)?|n/a|na|null|none)\s*(%|GW|MW|kW|kg|g|m|km|USD|EUR|INR|M|B|K)?(?=$|\s*[,;\n.]|\s+and\b|\s*\([^)]{1,28}\))""",
        re.IGNORECASE,
    )
    has_data_cue = bool(
        re.search(
            r"\b(?:chart|graph|plot|bar|line|pie|donut|doughnut|histogram|scatter|data|dataset|values?|compare|comparison|sales|revenue|profit|budget|expenses?|score|scores|rate|rates|count|total|percent|percentage|metrics?|trend|breakdown|distribution|stats?|statistics|survey|table)\b",
            text,
            re.IGNORECASE,
        )
    )
    matches = list(pair_re.finditer(data_text))
    if len(matches) >= 2:
        has_struct_delim = any(m.group(2) in (":", "=") for m in matches)
        has_unit_or_curr = any(bool(m.group(3) or m.group(5)) for m in matches)
        if not (has_data_cue or has_struct_delim or has_unit_or_curr or len(matches) >= 3):
            matches = []
    if len(matches) >= 2:
        raw_pairs: list[tuple[str, float | None, str]] = []
        for idx_m, m in enumerate(matches[:60]):
            lbl = m.group(1).strip(" .\"'")
            if idx_m == 0:
                lbl = re.sub(
                    r"^(?:draw|create|make|plot|show|give|generate|build|visualize)\s+(?:me\s+)?(?:a|an|the)?\s*(?:bar|line|pie|donut|scatter|histogram|data)?\s*(?:chart|graph|plot)?\s*",
                    "",
                    lbl,
                    flags=re.IGNORECASE,
                ).strip()
            lbl = re.sub(
                r"^(?:.*?\b(?:for|of|with|from|using|data|values|categories|showing|comparing|across)\s+)" if idx_m == 0 else r"^(?:for|of|with|from|using|data|values|categories|showing|comparing)\s+",
                "",
                lbl,
                flags=re.IGNORECASE,
            ).strip()
            if not lbl or lbl.lower() in ("example", "sample", "chart", "graph", "data"):
                continue
            num_s = m.group(4).replace(",", "").strip()
            if num_s.lower() in ("n/a", "na", "null", "none"):
                val: float | None = None
            else:
                try:
                    val = float(num_s)
                except ValueError:
                    continue
            u = (m.group(3) or m.group(5) or "").strip()
            raw_pairs.append((lbl, val, u))
        if len(raw_pairs) >= 2 and any(p[1] is not None for p in raw_pairs):
            peer_words = [len(p[0].split()) for p in raw_pairs[1:] if p[0].split()]
            max_peer_w = max(peer_words) if peer_words else 1
            first_words = raw_pairs[0][0].split()
            if len(first_words) > max(max_peer_w + 1, 3):
                raw_pairs[0] = (" ".join(first_words[-max_peer_w:]), raw_pairs[0][1], raw_pairs[0][2])
            labels = [p[0][:60] for p in raw_pairs]
            values = [p[1] for p in raw_pairs]
            units = [p[2] for p in raw_pairs if p[2]]
            unit = units[0] if units and len(set(units)) == 1 else ""
            return {"labels": labels, "values": values, "points": [], "unit": unit, "ordered": True}

    # 3. Delimited "Label Value" / "Label (Value)" / "Label - Value" items (e.g. "Solar 42, Wind 35")
    if any(sep in data_text for sep in (",", ";", "\n")):
        seg_src = data_text
        if first_colon <= 0:
            m_lead = re.search(
                r"\b(?:with|from|using|data|values|comparing|of|for)\s+([A-Za-z0-9].+)$",
                data_text,
                re.IGNORECASE,
            )
            if m_lead and ("," in m_lead.group(1) or ";" in m_lead.group(1)):
                seg_src = m_lead.group(1)
        chunks = [c.strip() for c in re.split(r"\s*[,;\n]+\s*|\s+\band\b\s+", seg_src) if c.strip()]
        item_re = re.compile(
            r"""^["']?([\w\u0900-\u097F][\w\u0900-\u097F _&./]{0,36}?)["']?\s*(?:-|\(|at)?\s*([\$₹€£])?\s*(-?\d+(?:,\d{3})*(?:\.\d+)?)\s*(%|GW|MW|kW|kg|g|m|km|USD|EUR|INR|M|B|K)?\)?$""",
            re.IGNORECASE,
        )
        labels = []
        values = []
        units = []
        for ch in chunks[:60]:
            ch_clean = re.sub(r"^(?:[-*•]\s*)", "", ch).strip()
            im = item_re.match(ch_clean)
            if not im:
                continue
            lbl = im.group(1).strip(" .\"'-")
            if not lbl or re.match(r"^(?:bar|line|pie|donut|chart|graph|data|values|plot|create|make|show)$", lbl, re.I):
                continue
            try:
                val = float(im.group(3).replace(",", ""))
            except ValueError:
                continue
            u = (im.group(2) or im.group(4) or "").strip()
            labels.append(lbl[:60])
            values.append(val)
            if u:
                units.append(u)
        if len(labels) >= 2:
            unit = units[0] if units and len(set(units)) == 1 else ""
            return {"labels": labels, "values": values, "points": [], "unit": unit, "ordered": True}

    return None


def _extract_required_labels_and_units(cmd: str, dataset: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if dataset:
        if dataset.get("labels"):
            out["labels"] = list(dataset["labels"])
        if dataset.get("unit"):
            out["unit"] = dataset["unit"]
    # Extract "Y vs X" / "Y against X" axis expectations
    m_vs = re.search(
        r"\b([A-Za-z][A-Za-z0-9 _\-]{1,28}?)\s+(?:vs\.?|versus|against)\s+([A-Za-z][A-Za-z0-9 _\-]{1,28}?)(?=\s+(?:for|of|with|in|from|on|interactively)\b|[.,?!]|$)",
        cmd or "",
        re.IGNORECASE,
    )
    if m_vs:
        out["y_label"] = m_vs.group(1).strip()
        out["x_label"] = m_vs.group(2).strip()
    m_unit = re.search(r"\((%|GW|MW|kW|kPa|atm|bar|K|°C|°F|m/s|m|s|kg|mol|USD|EUR|INR|\$)\)", cmd or "")
    if m_unit and "unit" not in out:
        out["unit"] = m_unit.group(1)

    low = (cmd or "").lower()
    # Distinguish selection/ranking criterion vs plotted quantity (e.g. "population ... comparing the five largest economies")
    m_rank = re.search(
        r"\b((?:top|largest|biggest|smallest|highest|lowest)\s+(?:\d+|two|three|four|five|six|seven|eight|ten)\s+[a-z][a-z\s]{2,32}|by\s+(?:gdp|economic\s+size|population|area|revenue|market\s+cap))\b",
        low,
    )
    if m_rank:
        out["ranking_criterion"] = m_rank.group(1).strip()
    m_qty = re.search(
        r"\b(population|nominal\s+gdp|gdp\s+per\s+capita|gdp|economic\s+growth|inflation|unemployment|revenue|sales|profit|budget|exports?|imports?|temperature|emissions?)\b",
        low,
    )
    if m_qty:
        out["plotted_quantity"] = m_qty.group(1).strip()
    m_period = re.search(r"\b((?:19|20)\d{2}(?:\s*(?:to|-|–)\s*(?:19|20)\d{2})?|Q[1-4]\s*(?:19|20)\d{2})\b", cmd or "", re.IGNORECASE)
    if m_period:
        out["reference_period"] = m_period.group(1).strip()
    return out


_GENERIC_DIAGRAM_VISUAL_RE = re.compile(
    r"\b(?:diagrams?|diagrammatic(?:ally)?|schematics?(?:ally)?|pictorial(?:ly)?|sketch(?:es)?|concept\s+maps?|mind\s*maps?|visual\s+diagrams?)\b",
    re.IGNORECASE,
)
_OPEN_ILLUSTRATION_VISUAL_RE = re.compile(
    r"\b(?:illustrat(?:e|es|ed|ing|ions?|ive)|figures?|relevant\s+(?:visual|illustration|figure)|"
    r"visual(?:ly)?\s+(?:explanation|aid|aids|representation|guide|example|intuition)|"
    r"(?:show|draw|depict|render|include|add)\s+(?:a\s+|an\s+|the\s+|some\s+)?(?:visuals?|figures?|sketches?|illustrations?)|"
    r"visuali[sz](?:e|es|ed|ing|ation|ations))\b",
    re.IGNORECASE,
)


def parse_visual_intent(
    command: str,
    resolved_topic: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Single authoritative visual-intent normalizer and analyzer used across
    deliverable classification, signal routing, and topic extraction.
    """
    cmd = normalize_visual_terms(normalize_informal_command((command or "").strip()))
    low = cmd.lower()
    res_norm = normalize_visual_terms(resolved_topic or "").lower()
    eff_low = f"{low} {res_norm}".strip()
    raw_stripped = strip_visual_modifiers(cmd)
    fallback_subj = _extract_subject_from_turn(raw_stripped) or _extract_subject_from_turn(cmd)
    clean_subj = resolved_topic or fallback_subj or raw_stripped or cmd[:80]
    clean_subj = strip_visual_modifiers(clean_subj) or fallback_subj or clean_subj
    has_generic = bool(_GENERIC_DIAGRAM_VISUAL_RE.search(low))
    has_illust = bool(_OPEN_ILLUSTRATION_VISUAL_RE.search(low))
    has_plot_math = bool(
        re.search(
            r"\b(?:plots?|plotting|graphs?|sine|cosine|fourier|waveforms?|harmonics|spectrum|curves?|equations?|formulas?|x\^|sin\(|cos\()\b",
            low,
        )
    )
    wants_visual = bool(
        has_generic
        or has_illust
        or re.search(r"\b(?:flow\s*chart|bar\s+chart|line\s+chart|pie\s+chart|donut\s+chart|scatter\s+plot|histogram|plot\s+(?:of|its)|graph\s+of)\b", low)
    )
    return {
        "normalized_cmd": cmd,
        "low": low,
        "eff_low": eff_low,
        "wants_visual": wants_visual,
        "is_optional": bool(_CONDITIONAL_VISUAL_RE.search(low)),
        "has_generic_diagram": has_generic,
        "has_illustration": has_illust,
        "has_plot_or_math_cue": has_plot_math,
        "clean_topic": clean_subj,
    }


def classify_deliverables(
    command: str,
    resolved_topic: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> tuple[list[DeliverableSpec], bool, str, bool]:
    """
    Classify exact user-expected deliverables using a unified visualization taxonomy
    and single authoritative visual-intent normalization layer.
    Returns (deliverables, code_requested, clean_topic, code_only_visual).
    """
    vi = parse_visual_intent(command, resolved_topic=resolved_topic, attachments=attachments)
    cmd = vi["normalized_cmd"]
    low = vi["low"]
    eff_low = vi["eff_low"]
    att_exts = {
        Path(str(a.get("path") or a.get("name") or "")).suffix.lower()
        for a in (attachments or [])
    }

    explicit_no_code = bool(_NO_CODE_RE.search(low))
    sem = analyze_command_semantics(cmd, has_attachments=bool(attachments))
    if "source_code" in sem["exclusions"]:
        explicit_no_code = True
    code_requested = (not explicit_no_code) and bool(
        _CODE_REQ_RE.search(low)
        or (
            _EDU_CODING_QA_RE.search(low)
            and re.search(
                r"(?:\b(?:code|program|script|snippet|implementation|written\s+in|coded\s+in|in\s+c\s+language|in\s+python|in\s+java|in\s+javascript|in\s+rust|in\s+go|in\s+sql)\b|\bin\s+c\+\+(?=\W|$))",
                low,
            )
        )
        or re.search(
            r"\b(?:python|java|javascript|typescript|rust|go|sql|c\s+language)\s+(?:example|snippet|implementation|program|code|script)\b|\bc\+\+(?=\W)\s*(?:example|snippet|implementation|program|code)\b",
            low,
        )
    )

    wants_inline_too = bool(
        re.search(r"\b(?:and\s+(?:also\s+)?(?:plot|render|show|display|draw)|in\s+(?:the\s+)?chat|visual\s+graph|using\s+equations\s+and\s+graphs)\b", low)
    )
    _explicit_canvas_word_d = re.search(
        r"\b(?:plot|graph|chart|diagrams?|diagrammatic(?:ally)?|schematics?|flowchart|interactive(?:ly)?|sliders?|widget|explorer|visuali[sz](?:e|ation)|illustrat(?:e|ions?|ive)|figures?|sketch(?:es)?|draw)\b",
        low,
    )
    code_only_visual = bool(
        code_requested
        and not wants_inline_too
        and (
            _CODE_ONLY_LEAD_RE.search(_strip_polite_openers(cmd))
            or (_EDU_CODING_QA_RE.search(low) and not _explicit_canvas_word_d)
        )
    )

    explicit_chart_type, explicit_chart_family = _detect_explicit_chart_type(cmd)
    # Only inherit resolved_topic flowchart/chart cues when current command doesn't already lock an explicit chart type
    if not explicit_chart_type and not _has_explicit_new_subject(cmd) and resolved_topic:
        explicit_chart_type, explicit_chart_family = _detect_explicit_chart_type(resolved_topic)

    inline_dataset = None if code_only_visual else _extract_inline_dataset(cmd)
    inline_formula = _extract_inline_math_expr(cmd) if _has_explicit_math_formula(cmd) else ""
    req_labels_units = _extract_required_labels_and_units(cmd, inline_dataset)

    _is_web_ui_slider = bool(
        re.search(r"https?://|\b(?:127\.0\.0\.1|localhost)\b", low)
        and re.search(r"\b(?:set|drag|move|slide|filter)\b.{0,28}\bsliders?\b", low)
    )
    explicit_widget_cues = (not _is_web_ui_slider) and (
        bool(
            re.search(
                r"\b(?:interactive(?:ly)?|sliders?|adjust\w*|explorer|simulator|stepper|live\s+demo|manipulate|dynamic\s+(?:plot|graph|chart|widget|explorer|visuali[sz]ation))\b",
                low,
            )
        ) or (not _has_explicit_new_subject(cmd) and bool(
            re.search(
                r"\b(?:interactive(?:ly)?|sliders?|explorer|simulator|stepper|live\s+demo|manipulate)\b",
                eff_low,
            )
        ))
    )
    is_os_calculator_launch = bool(
        re.search(r"\b(?:open|launch|start|close|quit|focus|maximize|minimize|restore)\s+(?:the\s+|my\s+)?(?:windows\s+)?calculator(?:\s+app)?\b", low)
    )
    is_interactive = bool(
        (
            explicit_widget_cues
            or (re.search(r"\bcalculator\b", low) and not code_requested and not is_os_calculator_launch)
        )
        and explicit_chart_type not in ("flowchart", "bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram")
        and not (code_requested and not re.search(r"\b(?:interactive(?:ly)?|sliders?|widget|explorer)\b", low))
    )
    has_explicit_compare = bool(
        re.search(
            r"\b(?:compare|comparison\s+of|difference\s+between|pros?\s+(?:and|&)\s+cons?|trade[\s\-]?offs?\s+between)\b",
            low,
        )
    )
    has_plot_or_func_cue = bool(
        re.search(
            r"\b(?:plot|graph|sine|cosine|fourier|waveform|curve|visuali[sz]e|visuali[sz]ation|"
            r"explorer|interactive(?:ly)?|sliders?|function|x\^|sin\(|cos\()\b",
            low,
        )
    )
    is_comparison = (
        (not code_only_visual)
        and (not explicit_chart_type)
        and (inline_dataset is None)
        and (has_explicit_compare or (bool(re.search(r"\b(?:versus|vs\.?)\b", low)) and not has_plot_or_func_cue))
        and not any(w in low for w in ("word", ".docx", ".pptx", ".pdf"))
        and not re.search(r"\b(?:plot|graph|sine|cosine|fourier|waveform|curve|x\^|sin\(|cos\()\b", low)
    )
    is_quiz = (not code_only_visual) and bool(
        re.search(r"\b(?:quiz|mcq|test\s+me|practice\s+questions?|multiple\s+choice|check\s+my\s+understanding)\b", low)
    )
    is_flashcards = (not code_only_visual) and bool(
        re.search(r"\b(?:flash\s*cards?|study\s+cards?|revision\s+cards?|revise\s+with\s+cards)\b", low)
    )

    is_flowchart = (not code_only_visual) and (explicit_chart_type == "flowchart")
    has_spreadsheet_att = bool(att_exts & {".xlsx", ".csv"})
    has_image_att = bool(att_exts & {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})

    is_prob_dist = bool(_PROBABILITY_DIST_RE.search(low)) or (
        not _has_explicit_new_subject(cmd) and bool(_PROBABILITY_DIST_RE.search(eff_low))
    )
    has_struct_diagram_cue = bool(_EXPLICIT_STRUCT_DIAGRAM_RE.search(low)) or (
        not _has_explicit_new_subject(cmd) and bool(_EXPLICIT_STRUCT_DIAGRAM_RE.search(eff_low))
    )
    has_strict_cs_struct = bool(
        re.search(
            r"\b(?:binary\s+search\s+tree|\bbst\b|avl\s+tree|linked\s+list|hash\s+table|memory\s+hierarchy|cache\s+mapping|datapath)\b",
            low,
        )
    )
    has_generic_diagram_word = bool(vi["has_generic_diagram"])
    has_illustration_word = bool(vi["has_illustration"])
    vis_necessity = "optional" if vi["is_optional"] else "explicit"

    is_empirical_data_graph = bool(
        re.search(r"\b(?:plots?|graphs?|charts?|visuali[sz]e|show|draw|create|make|generate)\b", low)
        and (_EMPIRICAL_DATA_CUE_RE.search(low) or inline_dataset is not None)
        and not inline_formula
        and not is_prob_dist
        and not has_struct_diagram_cue
        and not has_strict_cs_struct
        and not re.search(r"\b(?:fourier|sine|cosine|waveform|harmonic|equation|formula)\b", low)
    )

    is_data_chart = (not code_only_visual) and (not is_flowchart) and bool(
        (explicit_chart_type in ("bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"))
        or (re.search(r"\bdata\s+charts?\b|\bcharts?\b", low) and not re.search(r"\b(?:flow\s*chart|fourier|sine|cosine|waveform)\b", low))
        or (has_spreadsheet_att and re.search(r"\b(?:plot|chart|graph|visuali[sz]e|trend|breakdown|spend|sales|metrics?)\b", low))
        or is_empirical_data_graph
    )

    is_image_gallery = bool(
        has_image_att
        and not any(w in low for w in ("word", ".docx", ".pptx", ".pdf"))
        and re.search(r"\b(?:show|display|preview|view|open|inspect|gallery|zoom|image|photo|picture|diagram|screenshot)\b", low)
    )

    explicit_diag_word = bool(re.search(r"\b(?:diagram|block\s+diagram|architecture|memory\s+hierarchy|cache\s+mapping|datapath|topology)\b", low))
    is_diagram = (
        (not is_flowchart)
        and (not is_data_chart)
        and (not code_only_visual)
        and (not is_prob_dist)
        and (not inline_formula)
        and (not (is_interactive and not explicit_diag_word))
        and bool(
            (has_struct_diagram_cue and (has_generic_diagram_word or has_illustration_word or re.search(r"\b(?:draw|show|explain)\b", eff_low)))
            or has_generic_diagram_word
            or (has_illustration_word and not re.search(r"\b(?:plots?|graphs?|curves?|waveforms?|harmonics|spectrum|equations?|formulas?)\b", low))
        )
    )

    is_math_graph = (
        (not code_only_visual)
        and (not is_flowchart)
        and (not is_data_chart)
        and (not is_comparison)
        and bool(
            inline_formula
            or (is_prob_dist and (has_generic_diagram_word or has_illustration_word or re.search(r"\b(?:plots?|graphs?|curves?|draw|render|show|with\s+a)\b", low)))
            or re.search(r"\b(?:plots?|plotting|graphs?|curves?|waveforms?|harmonics|spectrum)\b", low)
            or (re.search(r"\bvisuali[sz](?:e|ation)\b", low) and not is_diagram)
            or re.search(r"\b(?:draw|render)\s+(?:a\s+|an\s+|the\s+)?(?:example\s+)?(?:graph|plot|curve|wave|function|distribution|signal)\b", low)
            or (is_interactive and not is_diagram and not re.search(r"\b(?:calculator|binary\s+search|sorting|stack|queue|tree\s+traversal|quiz|flashcards)\b", eff_low))
        )
    )

    has_math = bool(re.search(r"\b(?:equations?|formulas?|fourier|integrals?|derivatives?|theorems?|proof|series|solve\s+for)\b", eff_low))
    has_explanation = bool(
        re.search(r"\b(?:explain|understand|why\s+(?:do|to)\s+we\s+use|what\s+is|what\s+are|concept|teach|compare|tutorial|simple\s+way|easy\s+way|\bez\b|logic|summary|how\s+does|how\s+is)\b", low)
    )

    clean_topic = vi["clean_topic"] or resolved_topic or _extract_subject_from_turn(cmd) or cmd[:80]

    # Source provenance determination:
    # - Attached/inline/illustrative take priority.
    # - Broad general-knowledge world/demographic reference comparisons (without live prices, private records,
    #   specific multi-year series "2010 to 2024", or exact annual commodity/sector data "in 2023") allow
    #   ordered resolution (Vault -> local files -> clearly qualified model-estimated historical figures).
    # - Specific empirical datasets & live stats default to `unavailable_offline` unless Vault/file data exists.
    is_live_volatile_or_empirical_series = bool(re.search(
        r"\b(?:today'?s?|right\s+now|live|real[\s\-]?time|yesterday'?s?|this\s+(?:week|month|morning|afternoon)|"
        r"current\s+(?:stock|share|crypto|bitcoin|eth|exchange|weather|temperature|score|price)|"
        r"my\s+(?:bank|account|personal|recent\s+expenses|downloads)|"
        r"(?:from|between)\s+(?:19|20)\d{2}\s+(?:to|and|-|–)\s+(?:19|20)\d{2}|"
        r"\b(?:in|for|during)\s+(?:19|20)\d{2}\b|"
        r"quarterly|annual\s+(?:trends?|rainfall|exports?|imports?|output|sales|revenue|inflation)|"
        r"mining|rainfall|exports?|imports?|survey|census|revenue|budget|profit)\b",
        low,
    ))
    is_general_macro_comparison = bool(
        re.search(
            r"\b(?:largest\s+economies|top\s+\d+\s+(?:economies|countries)|most\s+populous|"
            r"five\s+largest|top\s+five|g7|g20|continents|planets|oceans|mountains|"
            r"world\s+population|population\s+(?:of|by)\s+(?:the\s+)?(?:largest|top|major|countries|continents))\b",
            low,
        )
    )
    if has_spreadsheet_att or has_image_att:
        provenance = "attached_file"
    elif inline_dataset is not None or inline_formula:
        provenance = "user_supplied"
    elif _ILLUSTRATIVE_EXAMPLE_RE.search(low):
        provenance = "illustrative_example"
    elif is_data_chart and not inline_dataset:
        # Never encourage fabricating empirical/historical figures offline without a grounded source
        provenance = "unavailable_offline"
    elif is_math_graph or is_prob_dist or is_interactive:
        provenance = "mathematical_definition"
    else:
        provenance = "local_knowledge"

    deliverables: list[DeliverableSpec] = []
    seen_types: set[str] = set()

    def _add(
        dtype: str,
        required: bool = True,
        detail: str = "",
        *,
        vis_family: str = "",
        exact_type: str = "",
        eq_or_data: Any = "",
        labels_units: dict[str, Any] | None = None,
        inter_req: bool = False,
        prov: str = "",
        necessity: str = "explicit",
    ) -> None:
        if dtype not in seen_types:
            seen_types.add(dtype)
            deliverables.append(
                DeliverableSpec(
                    type=dtype,
                    required=required,
                    detail=detail,
                    visualization_family=vis_family,
                    exact_component_type=exact_type,
                    subject=clean_topic,
                    equation_or_dataset=eq_or_data,
                    required_labels_units=dict(labels_units or {}),
                    interactivity_required=inter_req,
                    source_provenance=prov,
                    necessity=necessity,
                )
            )

    if is_interactive:
        i_family = (
            VisualizationFamily.EDUCATIONAL_SIMULATION
            if re.search(r"\b(?:calculator|binary\s+search|sorting|stack|queue|tree\s+traversal)\b", eff_low)
            else (VisualizationFamily.PROBABILITY_DISTRIBUTION if is_prob_dist else VisualizationFamily.INTERACTIVE_EXPLORER)
        )
        _add(
            DeliverableType.INTERACTIVE_WIDGET,
            True,
            "Interactive browser widget",
            vis_family=i_family,
            exact_type="interactive_widget" if i_family != VisualizationFamily.EDUCATIONAL_SIMULATION else "",
            eq_or_data=inline_formula or inline_dataset or "",
            labels_units=req_labels_units,
            inter_req=True,
            prov=provenance,
            necessity=vis_necessity,
        )
    if is_image_gallery:
        _add(DeliverableType.IMAGE_GALLERY, True, "Offline local image gallery", exact_type="image_gallery", prov="attached_file", necessity=vis_necessity)
    if is_comparison:
        _add(
            DeliverableType.COMPARISON,
            True,
            "Side-by-side adaptive comparison",
            vis_family=VisualizationFamily.CATEGORICAL_COMPARISON,
            exact_type="comparison",
            prov="local_knowledge",
            necessity=vis_necessity,
        )
    if is_quiz:
        _add(
            DeliverableType.QUIZ,
            True,
            "Interactive quiz with deterministic grading",
            vis_family=VisualizationFamily.EDUCATIONAL_SIMULATION,
            exact_type="quiz",
            inter_req=True,
            prov="local_knowledge",
            necessity=vis_necessity,
        )
    if is_flashcards:
        _add(
            DeliverableType.FLASHCARDS,
            True,
            "Interactive study flashcards",
            vis_family=VisualizationFamily.EDUCATIONAL_SIMULATION,
            exact_type="flashcards",
            inter_req=True,
            prov="local_knowledge",
            necessity=vis_necessity,
        )
    is_discrete_seq_req = bool(
        re.search(r"\b(?:discrete\s+(?:sequence|signal|function|plot)|sequence\s+[a-zA-Z]|x\[[nk]\]|a_[nk]|a\([nk]\))\b", low)
    )
    if is_math_graph:
        m_family = (
            VisualizationFamily.PROBABILITY_DISTRIBUTION if is_prob_dist
            else (VisualizationFamily.DISCRETE_SEQUENCE if is_discrete_seq_req else VisualizationFamily.CONTINUOUS_FUNCTION)
        )
        _add(
            DeliverableType.MATHEMATICAL_GRAPH,
            True,
            "Rendered mathematical / signal plot",
            vis_family=m_family,
            exact_type="" if is_interactive else "math_graph",
            eq_or_data=inline_formula,
            labels_units=req_labels_units,
            inter_req=is_interactive,
            prov=provenance,
            necessity=vis_necessity,
        )
    if is_data_chart:
        d_family = explicit_chart_family or (
            VisualizationFamily.TIME_SERIES
            if re.search(r"\b(?:over\s+time|years?|months?|quarters?|quarterly|annual|trend)\b", low)
            else VisualizationFamily.CATEGORICAL_COMPARISON
        )
        _add(
            DeliverableType.DATA_CHART,
            True,
            "Rendered data chart",
            vis_family=d_family,
            exact_type=explicit_chart_type,
            eq_or_data=inline_dataset or "",
            labels_units=req_labels_units,
            inter_req=is_interactive,
            prov=provenance,
            necessity=vis_necessity,
        )
    if is_flowchart:
        _add(
            DeliverableType.FLOWCHART,
            True,
            "Rendered SVG flowchart",
            vis_family=VisualizationFamily.PROCESS_FLOWCHART,
            exact_type="flowchart",
            labels_units=req_labels_units,
            prov="local_knowledge",
            necessity=vis_necessity,
        )
    if is_diagram:
        d_fam = (
            VisualizationFamily.HIERARCHICAL_DIAGRAM
            if re.search(r"\b(?:tree|bst|avl|heap|hierarchy|layers|org)\b", eff_low)
            else (VisualizationFamily.STRUCTURAL_DIAGRAM if has_strict_cs_struct else "")
        )
        _add(
            DeliverableType.DIAGRAM,
            True,
            "Rendered educational visual/diagram",
            vis_family=d_fam,
            exact_type="educational_diagram" if has_strict_cs_struct else "",
            labels_units=req_labels_units,
            prov=provenance,
            necessity=vis_necessity,
        )
    if has_math and not code_only_visual:
        _add(DeliverableType.MATHEMATICS, True, "Formatted LaTeX equations")
    if code_requested:
        _add(DeliverableType.SOURCE_CODE, True, "Explicitly requested source code")
    if has_explanation or not deliverables:
        _add(DeliverableType.MARKDOWN, required=has_explanation or not deliverables, detail="Clear Markdown prose explanation")
    elif any(d.type in VISUAL_DELIVERABLE_TYPES for d in deliverables):
        # Provide brief contextual explanation alongside requested visuals
        _add(DeliverableType.MARKDOWN, required=False, detail="Supporting explanation of the visualization")

    return deliverables, code_requested, clean_topic, code_only_visual


# ── ARIA Canvas Deterministic Request Detection ───────────────────────────────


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


_STRICT_NUM_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?$")


def _parse_numeric_cell(val: Any) -> tuple[float | None, bool]:
    """Parse spreadsheet numeric cells safely -> (number, is_percent). Rejects space-separated numbers like '12 34'."""
    if isinstance(val, bool) or val is None:
        return None, False
    if isinstance(val, (int, float)):
        return float(val), False
    txt = str(val).strip()
    if not txt:
        return None, False
    is_pct = False
    if txt.endswith("%"):
        is_pct = True
        txt = txt[:-1].strip()
    # Strip a single leading/trailing currency symbol (do NOT strip internal whitespace)
    txt = re.sub(r"^[$₹€£]\s*", "", txt)
    txt = re.sub(r"\s*[$₹€£]$", "", txt)
    # Normalize sign before currency e.g. "-$1,234.50"
    m_neg_cur = re.match(r"^([+-])\s*[$₹€£]\s*(.+)$", txt)
    if m_neg_cur:
        txt = m_neg_cur.group(1) + m_neg_cur.group(2)
    if not _STRICT_NUM_RE.match(txt):
        return None, False
    try:
        return float(txt.replace(",", "")), is_pct
    except ValueError:
        return None, False


def _to_clean_float(val: Any) -> float | None:
    """Parse numeric cells including currency/comma thousands formatting; returns None for '12 34' or percent strings like '10%'."""
    num, is_pct = _parse_numeric_cell(val)
    if is_pct:
        return None
    return num


def _read_tabular_rows(path: Path, command_low: str = "", max_rows: int = 50000) -> tuple[list[list[Any]], str]:
    """Read rows from local .csv or .xlsx spreadsheet (safety-bounded), respecting requested sheet name if mentioned."""
    ext = path.suffix.lower()
    if ext == ".csv":
        with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
            out_rows: list[list[Any]] = []
            for r in csv.reader(fh):
                if any(str(c).strip() for c in r):
                    out_rows.append(r)
                    if len(out_rows) >= max_rows:
                        break
            return out_rows, path.stem
    if ext == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            selected_name = ws.title
            if command_low:
                for sname in wb.sheetnames:
                    sn_l = sname.strip().lower()
                    if sn_l and re.search(rf"(?<![a-z0-9]){re.escape(sn_l)}(?![a-z0-9])", command_low):
                        ws = wb[sname]
                        selected_name = sname
                        break
            out_rows = []
            for r in ws.iter_rows(values_only=True):
                if any(c is not None and str(c).strip() for c in r):
                    out_rows.append(list(r))
                    if len(out_rows) >= max_rows:
                        break
            return out_rows, selected_name
        finally:
            wb.close()
    return [], ""


def _build_chart_from_spreadsheet_attachment(attachments: list[dict[str, Any]] | None, low: str) -> dict[str, Any] | None:
    """Build exact data_chart + measured metric_summary components from an attached .xlsx or .csv file."""
    if not attachments or not re.search(r"\b(?:plot|chart|bar|line|pie|donut|scatter|histogram|graph|visuali[sz]e|trend|breakdown|metrics?|summary)\b", low):
        return None
    target_path: Path | None = None
    for att in attachments[:4]:
        p = Path(str(att.get("path") or ""))
        if p.suffix.lower() in (".xlsx", ".csv") and p.exists() and p.is_file():
            target_path = p
            break
    if target_path is None:
        return None

    rows, sheet_name = _read_tabular_rows(target_path, command_low=low)
    if len(rows) < 2:
        return None

    headers = [str(h if h is not None else f"Col {i+1}").strip() for i, h in enumerate(rows[0])]
    all_data_rows = rows[1:]
    total_rows = len(all_data_rows)
    data_rows = all_data_rows[:60]
    truncated = total_rows > len(data_rows)

    # Prefer non-numeric descriptive columns, skipping obvious long-notes columns when a shorter ID/Name exists
    label_col = 0
    best_label_score: tuple[int, int, float] | None = None
    for ci in range(len(headers)):
        nums = sum(1 for r in data_rows if ci < len(r) and _parse_numeric_cell(r[ci])[0] is not None)
        non_empty_lens = [
            len(str(r[ci]).strip())
            for r in data_rows
            if ci < len(r) and r[ci] is not None and str(r[ci]).strip()
        ]
        if not non_empty_lens:
            continue
        avg_len = sum(non_empty_lens) / len(non_empty_lens)
        h_low = headers[ci].lower()
        is_note_col = int(bool(re.search(r"\b(?:notes?|comments?|descriptions?|remarks?|details?|memo)\b", h_low)) or avg_len > 40)
        is_text_col = int(nums == 0)
        if is_text_col:
            cand_score = (is_text_col, -is_note_col, -abs(avg_len - 12.0))
            if best_label_score is None or cand_score > best_label_score:
                best_label_score = cand_score
                label_col = ci

    labels = [str(r[label_col] if label_col < len(r) and r[label_col] is not None else f"Row {idx+1}").strip()[:60] for idx, r in enumerate(data_rows)]
    series: list[dict[str, Any]] = []
    series_col_indices: list[int] = []
    series_is_pct: list[bool] = []
    for ci, h in enumerate(headers):
        if ci == label_col:
            continue
        vals: list[float | None] = []
        valid_cnt = 0
        pct_cnt = 0
        for r in data_rows:
            nv, is_pct = _parse_numeric_cell(r[ci] if ci < len(r) else None)
            if nv is not None:
                valid_cnt += 1
                if is_pct:
                    pct_cnt += 1
            vals.append(round(nv, 4) if nv is not None else None)
        if valid_cnt >= max(1, len(data_rows) // 2):
            all_pct = valid_cnt > 0 and pct_cnt == valid_cnt
            s_name = h or f"Series {len(series)+1}"
            if all_pct and "%" not in s_name:
                s_name = f"{s_name} (%)"
            series.append({"name": s_name, "values": vals, **({"unit": "%"} if all_pct else {})})
            series_col_indices.append(ci)
            series_is_pct.append(all_pct)
            if len(series) >= 4:
                break
    if not series:
        return None

    ctype = "bar_chart"
    if re.search(r"\b(?:donut|doughnut)\b", low):
        ctype = "donut_chart"
    elif re.search(r"\bpie\b", low):
        ctype = "pie_chart"
    elif re.search(r"\bhistogram\b", low):
        ctype = "histogram"
    elif re.search(r"\b(?:line|trend)\b", low):
        ctype = "line_chart"
    elif re.search(r"\bscatter\b", low):
        ctype = "scatter_plot"

    src_sheet = f" (sheet '{sheet_name}')" if (sheet_name and target_path.suffix.lower() == ".xlsx") else ""
    primary_ci = series_col_indices[0]
    all_finite_pairs: list[tuple[str, float]] = []
    for idx, r in enumerate(all_data_rows):
        nv, _ = _parse_numeric_cell(r[primary_ci] if primary_ci < len(r) else None)
        if nv is not None:
            lbl = str(r[label_col] if label_col < len(r) and r[label_col] is not None else f"Row {idx+1}").strip()[:60]
            all_finite_pairs.append((lbl, nv))

    source_note = (
        f"Showing first {len(labels)} of {total_rows} rows from {target_path.name}{src_sheet}; "
        f"summary statistics computed across all {len(all_finite_pairs)} valid rows."
        if truncated
        else f"Exact values parsed from {target_path.name}{src_sheet} ({len(labels)} rows)"
    )
    chart_comp = {
        "version": 1,
        "type": ctype,
        "title": f"{target_path.stem.replace('_', ' ').title()} ({ctype.replace('_', ' ').title()})",
        "data": {
            "title": f"Chart from {target_path.name}{src_sheet}",
            "labels": labels,
            "series": series,
            "x_label": headers[label_col] if label_col < len(headers) else "Category",
            "y_label": series[0]["name"],
            "truncated": truncated,
            "total_rows": total_rows,
            "displayed_rows": len(labels),
            "source_note": source_note,
        },
    }
    components: list[dict[str, Any]] = [chart_comp]
    if all_finite_pairs:
        tot = sum(v for _, v in all_finite_pairs)
        peak_lbl, peak_val = max(all_finite_pairs, key=lambda iv: iv[1])
        _, min_val = min(all_finite_pairs, key=lambda iv: iv[1])
        peak_pct = round((peak_val / tot) * 100.0, 1) if tot > 0 else 0.0
        components.append({
            "version": 1,
            "type": "metric_summary",
            "title": f"Measured Summary — {series[0]['name']}",
            "data": {
                "title": f"Measured Summary — {target_path.name}{src_sheet}",
                "truncated": truncated,
                "total_rows": total_rows,
                "displayed_rows": len(labels),
                "metrics": [
                    {"label": f"Total {series[0]['name']}", "value": round(tot, 2), "basis": "measured", "note": f"Across all {len(all_finite_pairs)} valid rows"},
                    {"label": "Average", "value": round(tot / len(all_finite_pairs), 2), "basis": "measured"},
                    {"label": "Min", "value": round(min_val, 2), "basis": "measured"},
                    {"label": "Max", "value": round(peak_val, 2), "basis": "measured"},
                    {"label": "Peak Item", "value": peak_lbl, "unit": str(round(peak_val, 2)), "percent": peak_pct, "basis": "measured"},
                ],
            },
        })
    return {"component": chart_comp, "components": components, "response_mode": ResponseMode.MIXED_RICH}


def _detect_structured_comparison(low: str) -> dict[str, Any] | None:
    """Comparison cards are generated at runtime by the AI + visualizer validator (zero canned presets)."""
    return None

def _extract_inline_math_expr(cmd: str) -> str:
    """Extract an explicit algebraic formula typed by the user (e.g. 'y = x^3 - 3*x', 'P(V) = n*R*T/V', 'a*cos(b*x) + c')."""
    m = re.search(
        r"(?:[A-Za-z_][A-Za-z0-9_]{0,15}\s*\(\s*[A-Za-z_][A-Za-z0-9_]{0,15}\s*\)|\b[A-Za-z_][A-Za-z0-9_]{0,3})\s*=\s*([A-Za-z0-9_.\s\+\-\*/\^\(\),]{2,100})",
        cmd,
        re.IGNORECASE,
    )
    if m:
        expr = m.group(1).strip(" .,;!?")
        expr = re.split(
            r"\s+(?:from|over|between|where|cleanly|briefly|trials?|on\s+(?:an?|the)\b|with\s+(?:sliders?|parameters?)|and\s+(?:explain|show|plot|[A-Za-z_]\w*\s*=))\b",
            expr,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        if expr and not re.fullmatch(r"-?\d+(?:\.\d+)?", expr) and re.search(r"[\^*/\+\-\(]|[A-Za-z]", expr):
            if not _PROSE_AFTER_NUM_RE.match(expr) and not re.search(r"\b(?:cleanly|briefly|appropriate|support|domain|trials?)\b", expr, re.I):
                return expr

    m_op = re.search(
        r"\b(?:for|of|plot|graph)\s+([A-Za-z0-9_.\(\)]+(?:\s*[\+\-\*/\^]\s*[A-Za-z0-9_.\(\)\s\+\-\*/\^]+)+)",
        cmd,
        re.IGNORECASE,
    )
    if m_op:
        cand = re.split(
            r"\s+(?:from|over|between|with\s+(?:sliders?|parameters?)|and\s+(?:explain|show|cos\(|sin\())\b",
            m_op.group(1).strip(" .,;!?"),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        if any(op in cand for op in ("+", "-", "*", "/", "^")):
            return cand

    m_fn = re.search(
        r"(?<![A-Za-z0-9_*/\^+\-])((?:\d+(?:\.\d+)?\s*\*\s*)?(?:sin|cos|tan|asin|acos|atan|sinh|cosh|tanh|exp|log|ln|sqrt|abs|sinc|normpdf)\s*\([^()]{1,60}\))",
        cmd,
        re.IGNORECASE,
    )
    if m_fn:
        return m_fn.group(1).strip()
    return ""


def _extract_explicit_domain(cmd: str) -> tuple[float, float] | None:
    """Parse explicit numeric range 'from A to B' when user supplied bounds."""
    m = re.search(
        r"(?:from|between|on|over)\s+(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s+(?:to|and)\s+(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        cmd,
        re.IGNORECASE,
    )
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        if hi > lo:
            return lo, hi
    return None


def _extract_explicit_multi_exprs(cmd: str) -> list[str]:
    """Extract multiple explicit formulas like 'Plot sin(x) and cos(x)' or 'f(x)=x^2, g(x)=x^3' without splitting call args or range clauses."""
    # Strip explicit domain range clauses first so "between -5 and 5" is never split on 'and'
    cleaned_cmd = re.sub(
        r"\s+(?:from|over|between|on)\s+-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\s+(?:to|and)\s+-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b",
        "",
        cmd or "",
        flags=re.IGNORECASE,
    )
    # Split on top-level ',', ';', or word 'and' outside parentheses
    parts: list[str] = []
    depth = 0
    start = 0
    i = 0
    n = len(cleaned_cmd)
    while i < n:
        ch = cleaned_cmd[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            if ch in (",", ";"):
                seg = cleaned_cmd[start:i].strip()
                if seg:
                    parts.append(seg)
                start = i + 1
            elif cleaned_cmd[i:i + 3].lower() == "and":
                prev_ok = (i == 0 or not cleaned_cmd[i - 1].isalnum())
                next_ok = (i + 3 >= n or not cleaned_cmd[i + 3].isalnum())
                if prev_ok and next_ok:
                    seg = cleaned_cmd[start:i].strip()
                    if seg:
                        parts.append(seg)
                    start = i + 3
                    i += 2
        i += 1
    tail = cleaned_cmd[start:].strip()
    if tail:
        parts.append(tail)

    found: list[str] = []
    fn_re = re.compile(
        r"\b((?:\d+(?:\.\d+)?\s*\*\s*)?(?:sin|cos|tan|asin|acos|atan|sinh|cosh|tanh|exp|log|ln|sqrt|abs|sinc|normpdf)\s*\([^()]+\)(?:\s*[\+\-\*/\^]\s*[A-Za-z0-9_.\(\)\s\+\-\*/\^]+)?)",
        re.IGNORECASE,
    )
    for part in parts:
        cleaned_p = re.sub(r"\s+(?:from|over|between)\s+-?\d+(?:\.\d+)?\s+(?:to|and)\s+-?\d+(?:\.\d+)?.*$", "", part, flags=re.IGNORECASE).strip()
        rhs = _extract_inline_math_expr(cleaned_p)
        if rhs and rhs not in found:
            found.append(rhs)
            continue
        for m in fn_re.finditer(cleaned_p):
            cand = m.group(1).strip(" .,;!?")
            if cand and cand not in found:
                found.append(cand)
    return found


def _build_interactive_math_widget(cmd: str, low: str, eff_low: str) -> dict[str, Any] | None:
    """
    Deterministic extractor ONLY when the user explicitly supplies an algebraic expression/formula.
    Conceptual requests ('parabola', 'exponential', 'ideal gas law', 'normal distribution') return None
    so genuine AI-directed runtime generation designs the model from first principles.
    """
    from core.canvas_schema import _SAFE_CONSTS, _SAFE_FUNCS, SafeMathExpression

    inline_expr = _extract_inline_math_expr(cmd)
    if not inline_expr:
        return None

    m_lhs = re.search(
        r"([A-Za-z_][A-Za-z0-9_]{0,15})\s*\(\s*([A-Za-z_][A-Za-z0-9_]{0,15})\s*\)\s*=",
        cmd,
    )
    indep_var = m_lhs.group(2) if m_lhs else "x"
    dep_label = m_lhs.group(1) if m_lhs else "y"
    norm_expr = inline_expr.replace("ln(", "log(").replace("e^x", "exp(x)")
    tokens = re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\b", norm_expr)
    known = _SAFE_FUNCS.keys() | _SAFE_CONSTS.keys() | {indep_var}
    free_syms = [t for idx, t in enumerate(tokens) if t not in known and t not in tokens[:idx] and len(t) <= 6][:6]

    dom = _extract_explicit_domain(cmd) or (
        (0.1, 10.0) if ("log(" in norm_expr or "sqrt(" in norm_expr) else (-6.283185, 6.283185)
    )

    if free_syms:
        try:
            SafeMathExpression(norm_expr, extra_vars=set(free_syms), variable=indep_var)
            ps = [
                {"id": s, "label": f"Parameter {s}", "default": 1.0 if s != "c" else 0.0, "min": -5.0, "max": 5.0, "step": 0.1}
                for s in free_syms
            ]
            is_q = indep_var == "x" and {"a", "b", "c"}.issubset(set(free_syms)) and ("x^2" in norm_expr.replace(" ", "") or "x**2" in norm_expr.replace(" ", ""))
            return {
                "component": {
                    "version": 1,
                    "type": "interactive_widget",
                    "title": f"Interactive Explorer: {inline_expr}",
                    "data": {
                        "widget_type": "function_explorer",
                        "template": "function_explorer",
                        "title": f"Interactive Explorer: {inline_expr}",
                        "variable": indep_var,
                        "expression": norm_expr,
                        "expressions": [{"expr": norm_expr, "label": f"{dep_label} = {inline_expr}"}],
                        "domain": {"min": dom[0], "max": dom[1]},
                        "x_label": indep_var,
                        "y_label": dep_label,
                        "sample_count": 240,
                        "analysis": "quadratic" if is_q else "general",
                        "parameters": ps,
                        "params": {p["id"]: p["default"] for p in ps},
                        "source_mode": "deterministic_expression",
                    },
                },
                "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
            }
        except Exception:
            return None

    try:
        SafeMathExpression(norm_expr, variable=indep_var)
        wrapped = f"A * ({norm_expr}) + c"
        ps = [
            {"id": "A", "label": "Scale Factor (A)", "default": 1.0, "min": -4.0, "max": 4.0, "step": 0.1},
            {"id": "c", "label": "Vertical Offset (c)", "default": 0.0, "min": -8.0, "max": 8.0, "step": 0.2},
        ]
        if "^3" in norm_expr or "^2" in norm_expr or "exp(" in norm_expr:
            if _extract_explicit_domain(cmd) is None:
                dom = (-6.0, 6.0)
        return {
            "component": {
                "version": 1,
                "type": "interactive_widget",
                "title": f"Interactive Graph: {inline_expr}",
                "data": {
                    "widget_type": "function_explorer",
                    "template": "function_explorer",
                    "title": f"Interactive Graph: {inline_expr}",
                    "variable": indep_var,
                    "expression": wrapped,
                    "expressions": [{"expr": wrapped, "label": f"{dep_label} = A·({inline_expr}) + c"}],
                    "domain": {"min": dom[0], "max": dom[1]},
                    "x_label": indep_var,
                    "y_label": dep_label,
                    "sample_count": 240,
                    "analysis": "general",
                    "parameters": ps,
                    "params": {p["id"]: p["default"] for p in ps},
                    "source_mode": "deterministic_expression",
                },
            },
            "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
        }
    except Exception:
        return None


def detect_canvas_request(
    command: str,
    resolved_topic: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """
    Detect strictly deterministic offline visual utilities:
    - Local attached images & CSV/XLSX spreadsheet charts
    - Fourier series harmonic convergence mathematical utility
    - Explicit mathematical formula(s) / inline numeric pairs supplied verbatim in prompt

    Conceptual visualizations (parabola, normal distribution, exponential, ideal gas law,
    BST/heap/pipeline diagrams, sorting flowcharts, comparison cards, calculators) return None
    so Orchestrator delegates them to genuine AI-directed runtime generation.
    """
    from core.canvas_schema import SafeMathExpression, compute_fourier_series

    cmd = normalize_visual_terms(normalize_informal_command((command or "").strip()))
    low = cmd.lower()
    topic_low = (resolved_topic or "").lower()
    eff_low = f"{low} {topic_low}".strip()

    # Negative guard: educational coding questions OR negated/document-solving requests without explicit visual cues
    _explicit_canvas_word = re.search(
        r"\b(?:plot|graph|chart|diagrams?|diagrammatic(?:ally)?|schematics?|flowchart|interactive(?:ly)?|sliders?|widget|explorer|visuali[sz](?:e|ation)|illustrat(?:e|ions?|ive)|figures?|sketch(?:es)?|draw)\b",
        low,
    )
    if (
        (_CODE_REQ_RE.search(low) or _EDU_CODING_QA_RE.search(low))
        and (_CODE_ONLY_LEAD_RE.search(_strip_polite_openers(cmd)) or not _explicit_canvas_word)
        and not _NO_CODE_RE.search(low)
    ):
        if not re.search(r"\b(?:and\s+(?:also\s+)?(?:plot|render|show\s+(?:the\s+)?graph)|in\s+(?:the\s+)?chat|visual\s+graph|using\s+equations\s+and\s+graphs)\b", low):
            return None

    # 0. Attached Local Images & Spreadsheets (strictly offline, exact values)
    img_req = _extract_local_image_gallery(attachments, low)
    if img_req is not None:
        return img_req
    sheet_req = _build_chart_from_spreadsheet_attachment(attachments, low)
    if sheet_req is not None:
        return sheet_req

    # Keep adaptive study/quiz/flashcard/comparison/diagram/flowchart generation routed to runtime AI synthesis
    if re.search(r"\b(?:quiz|mcq|test\s+me|practice\s+questions?|multiple\s+choice|flash\s*cards?|study\s+cards?|revision\s+cards?)\b", low):
        return None

    # 1. Explicit Data Charts & Flowcharts MUST take precedence over mathematical expression plotting
    explicit_chart_type, explicit_chart_family = _detect_explicit_chart_type(cmd)
    if explicit_chart_type == "flowchart":
        return None
    inline_dataset = _extract_inline_dataset(cmd)
    def _clean_chart_title(raw_cmd: str) -> str:
        t = re.sub(r"\s*:\s*.*$", "", (raw_cmd or "").strip())
        t = re.sub(
            r"^(?:create|make|draw|plot|show|generate|build|visualize)\s+(?:me\s+)?(?:a|an|the)?\s*(?:bar|line|pie|donut|scatter|histogram|data)?\s*(?:chart|graph|plot)?\s*(?:of|for|comparing|showing|with)?\s*",
            "",
            t,
            flags=re.IGNORECASE,
        ).strip()
        t = re.sub(r"\s+[A-Za-z0-9_]+\s*=.*$", "", t).strip(" ,.;:")
        return (t[:1].upper() + t[1:])[:84] if t else (_extract_subject_from_turn(raw_cmd) or "Data Visualization")[:84]

    if explicit_chart_type in ("bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"):
        if inline_dataset:
            req_lu = _extract_required_labels_and_units(cmd, inline_dataset)
            subj = _clean_chart_title(cmd)
            if explicit_chart_type == "scatter_plot" and inline_dataset.get("points"):
                series_payload = [{"name": subj[:48], "values": inline_dataset["points"]}]
                labels_payload = []
            elif inline_dataset.get("labels") and inline_dataset.get("values"):
                labels_payload = inline_dataset["labels"]
                series_payload = inline_dataset.get("series") or [{"name": req_lu.get("y_label") or inline_dataset.get("y_label") or "Values", "values": inline_dataset["values"]}]
            else:
                return None
            is_illustrative = bool(_ILLUSTRATIVE_EXAMPLE_RE.search(low) or re.search(r"\b(?:sample|example)\b|e\.g\.", low))
            return {
                "component": {
                    "version": 1,
                    "type": explicit_chart_type,
                    "title": subj[:100],
                    "data": {
                        "title": subj[:100],
                        "labels": labels_payload,
                        "series": series_payload,
                        "x_label": req_lu.get("x_label") or inline_dataset.get("x_label") or "",
                        "y_label": req_lu.get("y_label") or inline_dataset.get("y_label") or "",
                        "unit": req_lu.get("unit") or inline_dataset.get("unit") or "",
                        "illustrative": is_illustrative,
                        "source_note": "Illustrative sample values" if is_illustrative else "Exact values supplied by user",
                    },
                },
                "response_mode": ResponseMode.MIXED_RICH if re.search(r"\b(?:explain|understand|analyze|compare|summary)\b", low) else ResponseMode.CHART_EXPLANATION,
            }
        # Explicit data chart without inline numbers goes to AI synthesis / offline limitation handling (never math_graph)
        return None

    # Generic graph/chart with user-supplied categorical or scatter dataset (never route into math_graph)
    if inline_dataset and re.search(r"\b(?:plots?|graphs?|charts?|visuali[sz]e|draw|show)\b", low) and not _has_explicit_math_formula(cmd):
        req_lu = _extract_required_labels_and_units(cmd, inline_dataset)
        subj = _clean_chart_title(cmd)
        if inline_dataset.get("points"):
            return {
                "component": {
                    "version": 1,
                    "type": "scatter_plot",
                    "title": subj[:100],
                    "data": {
                        "title": subj[:100],
                        "labels": [],
                        "series": [{"name": subj[:48], "values": inline_dataset["points"]}],
                        "x_label": req_lu.get("x_label") or "x",
                        "y_label": req_lu.get("y_label") or "y",
                        "unit": req_lu.get("unit") or "",
                        "source_note": "Exact values supplied by user",
                    },
                },
                "response_mode": ResponseMode.CHART_EXPLANATION,
            }
        if inline_dataset.get("labels") and inline_dataset.get("values"):
            inferred_type = (
                "line_chart"
                if re.search(r"\b(?:over\s+time|years?|months?|quarters?|quarterly|annual|trend)\b", low)
                else "bar_chart"
            )
            return {
                "component": {
                    "version": 1,
                    "type": inferred_type,
                    "title": subj[:100],
                    "data": {
                        "title": subj[:100],
                        "labels": inline_dataset["labels"],
                        "series": [{"name": req_lu.get("y_label") or "Values", "values": inline_dataset["values"]}],
                        "x_label": req_lu.get("x_label") or "",
                        "y_label": req_lu.get("y_label") or "",
                        "unit": req_lu.get("unit") or inline_dataset.get("unit") or "",
                        "source_note": "Exact values supplied by user",
                    },
                },
                "response_mode": ResponseMode.CHART_EXPLANATION,
            }

    # 1b. Explicit Interactive Inline Formula OR Explicit Fourier Harmonic Utility
    is_interactive_req = any(
        w in low for w in ("interactive", "slider", "sliders", "adjust", "explorer", "live", "tune", "widget", "manipulate")
    )
    has_fourier_waveform = bool(re.search(r"\b(?:square|sawtooth|triangle|pulse)\s+wave\b|\b(?:square|sawtooth|triangle|pulse)\b", eff_low))
    has_non_preset_fourier_target = bool(
        re.search(r"\b(?:parabola|quadratic|cubic|exponential|half[\s\-]?wave|full[\s\-]?wave|rectified|ramp|step|cosine|sine|bell|gaussian|abs)\b|x\s*\^?\s*\*?\*?\s*[23]|\|x\|", eff_low)
        and not has_fourier_waveform
    )
    has_fourier_series_cue = bool(
        re.search(r"\b(?:fourier\s+series|square\s+wave|sawtooth|triangle\s+wave|pulse\s+wave|harmonics|gibbs)\b", eff_low)
    ) and not has_non_preset_fourier_target
    if has_fourier_series_cue and is_interactive_req:
        wf = "sawtooth" if "sawtooth" in eff_low else ("triangle" if "triangle" in eff_low else ("pulse" if "pulse" in eff_low else "square"))
        m_harm = re.search(r"\b(\d{1,2})\s+harmonics?\b", eff_low)
        m_freq = re.search(r"\bfreq(?:uency)?\s*=?\s*(\d+(?:\.\d+)?)\b", eff_low)
        harm_v = max(1, min(15, int(m_harm.group(1)))) if m_harm else 5
        freq_v = max(0.1, min(10.0, float(m_freq.group(1)))) if m_freq else 1.0
        return {
            "component": {
                "version": 1,
                "type": "interactive_demo",
                "title": "Interactive Fourier Series Explorer",
                "data": {
                    "template": "fourier_explorer",
                    "params": {"waveform": wf, "harmonics": harm_v, "frequency": freq_v, "amplitude": 1.0},
                },
            },
            "response_mode": ResponseMode.INTERACTIVE_EXPLANATION,
        }
    if is_interactive_req:
        math_widget = _build_interactive_math_widget(cmd, low, eff_low)
        if math_widget is not None:
            return math_widget

    # 1c. Reusable Mathematical Fourier Series Convergence Utility
    has_visual_cue = bool(
        re.search(r"\b(?:plots?|plotting|graphs?|curves?|waveforms?|harmonics|visuali[sz]e|draw|render|show\s+it|example\s+graph)\b", low)
    )
    if has_fourier_series_cue and has_visual_cue:
        wf = "sawtooth" if "sawtooth" in eff_low else ("triangle" if "triangle" in eff_low else ("pulse" if "pulse" in eff_low else "square"))
        m_harm = re.search(r"\b(\d{1,2})\s+harmonics?\b", eff_low)
        m_freq = re.search(r"\bfreq(?:uency)?\s*=?\s*(\d+(?:\.\d+)?)\b", eff_low)
        harm_v = max(1, min(15, int(m_harm.group(1)))) if m_harm else 7
        freq_v = max(0.1, min(10.0, float(m_freq.group(1)))) if m_freq else 1.0
        fourier_data = compute_fourier_series(
            waveform=wf,
            harmonics=harm_v,
            frequency=freq_v,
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

    # 2. Explicit Mathematical Expression Plotting Utility (ONLY when verbatim formula(s) are supplied)
    is_plot_req = bool(
        re.search(r"\b(?:plots?|plotting|graphs?|curves?|visuali[sz]e|draw)\b", low)
        and not _EMPIRICAL_DATA_CUE_RE.search(low)
        and not re.search(r"\b(?:charts?|diagrams?|flowcharts?)\b", low)
    )
    if is_plot_req and not is_interactive_req and _has_explicit_math_formula(cmd):
        m_lhs = re.search(
            r"([A-Za-z_][A-Za-z0-9_]{0,15})\s*\(\s*([A-Za-z_][A-Za-z0-9_]{0,15})\s*\)\s*=",
            cmd,
        )
        indep_var = m_lhs.group(2) if m_lhs else "x"
        dep_lbl = m_lhs.group(1) if m_lhs else "y"
        dom = _extract_explicit_domain(cmd)
        expr_candidates = _extract_explicit_multi_exprs(cmd)
        exprs: list[dict[str, str]] = []
        for raw_e in expr_candidates[:4]:
            norm_e = raw_e.replace("ln(", "log(")
            norm_e = re.sub(
                r"(?<![A-Za-z0-9_])e\^(\([^()]+\)|[+-]?[A-Za-z0-9_.]+)",
                lambda m: f"exp({m.group(1)[1:-1] if (m.group(1).startswith('(') and m.group(1).endswith(')')) else m.group(1)})",
                norm_e,
            )
            if not re.search(rf"\b{re.escape(indep_var)}\b", norm_e) and not re.search(r"[a-zA-Z]", norm_e):
                continue
            try:
                SafeMathExpression(norm_e, variable=indep_var)
                exprs.append({"expr": norm_e, "label": raw_e})
            except Exception:
                continue

        if exprs:
            joined_e = " ".join(it["expr"] for it in exprs)
            is_discrete_expr = bool(
                (indep_var in ("n", "k") or re.search(r"\b(?:discrete|sequence|pmf)\b", low))
                and not re.search(r"\bcontinuous\b", low)
            )
            if dom:
                x_min, x_max = dom
            elif is_discrete_expr:
                x_min, x_max = (1.0, 20.0) if (f"/{indep_var}" in joined_e.replace(" ", "") or "log(" in joined_e) else (0.0, 15.0)
            else:
                x_min, x_max = (-6.283185, 6.283185)
                if "log(" in joined_e or "sqrt(" in joined_e:
                    x_min, x_max = 0.05, 10.0
                elif "^3" in joined_e or "^2" in joined_e or "exp(" in joined_e:
                    x_min, x_max = -4.0, 4.0
            title = f"Plot of {', '.join(it['label'] for it in exprs)}"
            return {
                "component": {
                    "version": 1,
                    "type": "math_graph",
                    "title": title,
                    "data": {
                        "title": title,
                        "variable": indep_var,
                        "expressions": exprs,
                        "x_min": x_min,
                        "x_max": x_max,
                        "samples": 360,
                        "discrete": is_discrete_expr,
                        "x_label": indep_var,
                        "y_label": dep_lbl,
                        "source_mode": "deterministic_expression",
                    },
                },
                "response_mode": ResponseMode.CHART_EXPLANATION,
            }

    return None


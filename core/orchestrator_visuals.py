"""ARIA Orchestrator Canvas & Diagram Synthesis, Validation & Streaming Mixin (Phase 1 Modular)."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from config import DOCUMENTS_DIR, REACT_MAX_CONSECUTIVE_ERRORS, REACT_MAX_ITERATIONS, SCREENSHOT_TEMP_DIR
from core.canvas_schema import (
    _RESERVED_MATH_IDENTIFIERS,
    _SAFE_CONSTS,
    _SAFE_FUNCS,
    _SCI_NOT_RE,
    COMPONENT_REGISTRY,
    coerce_diagram_nodes_and_edges,
    get_component_capabilities,
    normalize_component_type,
    normalize_diagram_kind,
    parse_mermaid_pie_spec,
    parse_mermaid_to_flowchart_spec,
    validate_response_blocks,
    validate_visual_component,
)


def _extract_undeclared_math_symbols(exprs: list[str], known: set[str], max_syms: int = 8) -> list[str]:
    """Extract undeclared scalar constant/parameter identifiers from math expressions."""
    found: list[str] = []
    seen: set[str] = set()
    for raw in exprs:
        s = _SCI_NOT_RE.sub(" ", str(raw or ""))
        s = re.sub(
            r"^\s*(?:[a-zA-Z_][a-zA-Z0-9_]{0,15}(?:\s*\(\s*[a-zA-Z_][a-zA-Z0-9_]{0,15}\s*\))?)\s*=\s*",
            "",
            s,
        )
        for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\b(?!\s*\()", s):
            sym = m.group(1)
            if (
                sym in seen
                or sym in known
                or sym in _SAFE_FUNCS
                or sym in _SAFE_CONSTS
                or sym.lower() in _RESERVED_MATH_IDENTIFIERS
                or len(sym) > 12
            ):
                continue
            seen.add(sym)
            found.append(sym)
            if len(found) >= max_syms:
                return found
    return found


class _AriaCanvasStreamFilter:
    """Buffer potential ```aria-canvas fenced blocks during token streaming so raw JSON never flashes in chat UI."""

    _OPEN_MARKER = "```aria-canvas"

    def __init__(self) -> None:
        self._pending = ""
        self._in_canvas_fence = False

    def feed(self, delta: str) -> str:
        if not delta:
            return ""
        self._pending += delta
        out_parts: list[str] = []
        while self._pending:
            if self._in_canvas_fence:
                close_idx = self._pending.find("```")
                if close_idx == -1:
                    if len(self._pending) > 3:
                        self._pending = self._pending[-3:]
                    break
                after = close_idx + 3
                if after < len(self._pending) and self._pending[after] == "\r":
                    after += 1
                if after < len(self._pending) and self._pending[after] == "\n":
                    after += 1
                self._pending = self._pending[after:]
                self._in_canvas_fence = False
                continue

            tick_idx = self._pending.find("```")
            if tick_idx == -1:
                hold = 2 if self._pending.endswith("``") else (1 if self._pending.endswith("`") else 0)
                if hold:
                    if len(self._pending) > hold:
                        out_parts.append(self._pending[:-hold])
                    self._pending = self._pending[-hold:]
                else:
                    out_parts.append(self._pending)
                    self._pending = ""
                break

            if tick_idx > 0:
                out_parts.append(self._pending[:tick_idx])
                self._pending = self._pending[tick_idx:]

            low_head = self._pending.lower()
            if len(low_head) < len(self._OPEN_MARKER) and self._OPEN_MARKER.startswith(low_head):
                break
            if low_head.startswith(self._OPEN_MARKER):
                if len(low_head) == len(self._OPEN_MARKER):
                    break
                if low_head[len(self._OPEN_MARKER)] in (" ", "\t", "\r", "\n"):
                    self._in_canvas_fence = True
                    self._pending = self._pending[len(self._OPEN_MARKER):]
                    continue
            out_parts.append(self._pending[:3])
            self._pending = self._pending[3:]
        return "".join(out_parts)

    def flush(self) -> str:
        if self._in_canvas_fence:
            self._pending = ""
            return ""
        # Only swallow an incomplete ```aria-canvas opener (length > 3), never trailing closing ``` fences
        if len(self._pending) > 3 and self._OPEN_MARKER.startswith(self._pending.lower()):
            self._pending = ""
            return ""
        rem = self._pending
        self._pending = ""
        return rem


from core.content_validator import ContentValidator, sanitize_model_output
from core.contracts import (
    DeliverableType,
    FailureCategory,
    IntentCategory,
    OutcomeStatus,
    ResponseMode,
    RouteConfidence,
    TaskContract,
    VISUAL_DELIVERABLE_TYPES,
    VisualizationFamily,
)
from core.intent import (
    DocumentRequestSpec,
    IntentDecision,
    build_task_contract,
    classify_intent,
    detect_document_request,
    detect_domain_ambiguity,
    generate_smart_filename,
    is_document_followup,
    normalize_informal_command,
)
from core.orchestrator_types import (
    CHAT_SYSTEM_PROMPT,
    ORCHESTRATOR_SYSTEM_PROMPT,
    ExecutionResult,
    _ExecutionContext,
    _friendly_error_summary,
    _orch_db_proxy as db,
)
from core.prompts import EXECUTION_ORCHESTRATOR_PROMPT, build_chat_system_prompt
from core.recovery import RecoveryEngine, classify_failure
from core.task_manager import TaskState
from core.verifier import (
    VerificationEngine,
    VerificationReport,
    _component_has_valid_payload,
    verify_visual_contract_alignment,
)
from memory.logger import logger
from safety.secrets import redact_secrets, redact_structured
from safety.security import AuthorizationLedger, PermissionLevel, SecurityEngine, SideEffectCategory
from tools.registry import ToolRegistry, ToolResult


class OrchestratorVisualsMixin:
    """ARIA Orchestrator Canvas & Diagram Synthesis, Validation & Streaming Mixin (Phase 1 Modular)."""

    _PSEUDO_CHART_HDR_RE = re.compile(
        r"^\s*(?:%%[^\n]*\n\s*)*(?:xychart(?:-beta)?|barchart|linechart|piechart|areachart|scatterchart|quadrantchart|sankey(?:-beta)?)\b",
        re.IGNORECASE,
    )

    _CODE_SYNTAX_GUARD_RE = re.compile(
        r"\b(?:def\s+\w+|class\s+\w+|function\s+\w+|const\s+\w+\s*=|let\s+\w+\s*=|#include\s*<|SELECT\s+\w+\s+FROM|public\s+static|mov\s+[er]?[abcd]x)\b",
        re.IGNORECASE,
    )

    _CHAT_FENCE_SCAN_RE = re.compile(
        r"```(?P<lang>[a-zA-Z0-9_+#-]*)[ \t]*\n(?P<body>[\s\S]*?)```[ \t]*\n?",
        re.IGNORECASE,
    )

    _UNCLOSED_ARIA_CANVAS_RE = re.compile(
        r"(?:^|\n)```aria-canvas[ \t]*\n([\s\S]*)\Z",
        re.IGNORECASE,
    )


    @classmethod
    def _is_structural_pseudo_chart_fence(cls, lang: str, body: str) -> bool:
        """Detect unsupported chart pseudo-DSL fences (e.g. ```x64 barchart, xychart-beta, vega, ascii bars) via structural cues while preserving genuine source code."""
        low_lang = (lang or "").strip().lower()
        if low_lang in ("vega", "vega-lite", "chartjs", "echarts", "plotly", "ascii-chart", "barchart", "linechart", "piechart"):
            return True
        txt = (body or "").strip()
        if not txt:
            return False
        if cls._CODE_SYNTAX_GUARD_RE.search(txt):
            return False
        if cls._PSEUDO_CHART_HDR_RE.search(txt):
            return True
        # Structural chart spec: multiple chart-axis/series keys alongside numeric arrays or tabular bars
        chart_keys = len(re.findall(
            r"(?im)^\s*(?:x-axis|y-axis|x_axis|y_axis|title|series|categories|values|bars?|labels|datasets?|chart_type)\s*[:\[=]",
            txt,
        ))
        has_num_array = bool(re.search(r"\[\s*-?\d+(?:\.\d+)?(?:\s*,\s*-?\d+(?:\.\d+)?){1,}\s*\]", txt))
        if chart_keys >= 2 and (has_num_array or re.search(r'(?m)^\s*(?:bar|line|slice)\s+["\']?[A-Za-z]', txt)):
            return True
        # ASCII/Unicode bar chart lines (e.g. "Auth | ██████ 14")
        unicode_bars = len(re.findall(r"(?m)^[A-Za-z0-9 _\-]{2,24}\|\s*[█▓▒░▇▆▅=*#]{3,}", txt))
        if unicode_bars >= 2:
            return True
        return False


    @classmethod
    def _strip_unrequested_plotting_code(cls, text: str) -> str:
        """Remove unsolicited plotting scripts, pseudo-chart fences (xychart-beta/x64 barChart/vega/chartjs), aria-canvas fences, and fake HTML widgets while preserving ordinary code blocks."""
        def _clean_fence(m: re.Match[str]) -> str:
            full = m.group(0)
            lang = (m.group(1) or "").strip().lower()
            body = m.group(2) or ""
            if lang == "aria-canvas" or cls._is_structural_pseudo_chart_fence(lang, body):
                return "\n"
            if lang in ("python", "py", "") and re.search(r"\b(?:import\s+matplotlib|from\s+matplotlib|plt\.(?:plot|show|figure))\b", body, re.I):
                return "\n"
            return full

        cleaned = re.sub(
            r"(?:^|\n)(?:#{1,4}\s*Python[^\n]*\n+|(?:Here(?:'s| is)\s+(?:a\s+)?Python[^\n]*:\s*\n+))?"
            r"```([a-zA-Z0-9_+#-]*)[ \t]*\n([\s\S]*?)```[ \t]*\n?",
            _clean_fence,
            text or "",
            flags=re.IGNORECASE,
        )
        # Handle truncated trailing aria-canvas fence if unclosed
        cleaned = re.sub(r"(?:^|\n)```aria-canvas[ \t]*\n[\s\S]*\Z", "\n", cleaned, flags=re.IGNORECASE)
        # Strip raw inline fake widget HTML/range controls using balanced <div> nesting so following prose is preserved
        cleaned = cls._strip_fake_widget_divs(cleaned)
        return re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    @staticmethod
    def _strip_fake_widget_divs(text: str) -> str:
        opener_re = re.compile(
            r"(?:^|\n)[ \t]*<div[^>]*class=[\"'][^\"']*(?:aria-interactive-widget|control-group|widget-container)[^\"']*[\"'][^>]*>",
            re.IGNORECASE,
        )
        tag_re = re.compile(r"<(/?)div\b[^>]*>", re.IGNORECASE)
        out: list[str] = []
        pos = 0
        while True:
            m = opener_re.search(text, pos)
            if not m:
                out.append(text[pos:])
                break
            out.append(text[pos:m.start()])
            depth = 1
            scan_pos = m.end()
            end_pos = len(text)
            for tm in tag_re.finditer(text, scan_pos):
                if tm.group(1) == "/":
                    depth -= 1
                    if depth == 0:
                        end_pos = tm.end()
                        break
                elif not tm.group(0).rstrip().endswith("/>"):
                    depth += 1
            out.append("\n")
            pos = end_pos
        return "".join(out)


    @staticmethod
    def _schema_snippets_for_contract(contract: TaskContract) -> list[str]:
        """Return ONLY the JSON component schema snippets authorized by the task contract."""
        primary_dv = contract.primary_visual_deliverable() if hasattr(contract, "primary_visual_deliverable") else None
        vis_meta = getattr(contract, "visualization", {}) or {}
        deliv_types = [d.type for d in (contract.deliverables or []) if d.required]
        exact_req = normalize_component_type(
            (primary_dv.exact_component_type if primary_dv else "") or vis_meta.get("exact_component_type") or ""
        ) if ((primary_dv and primary_dv.exact_component_type) or vis_meta.get("exact_component_type")) else ""
        family_req = (primary_dv.visualization_family if primary_dv else "") or str(vis_meta.get("family") or "")
        wants_interactive = (
            DeliverableType.INTERACTIVE_WIDGET in deliv_types
            or contract.intent == IntentCategory.INTERACTIVE_EXPLANATION
            or bool(primary_dv and primary_dv.interactivity_required)
            or exact_req in ("interactive_widget", "interactive_demo", "interactive_calculator", "function_explorer")
        )

        SCHEMA_BANK = {
                "function_explorer": (
                'Schema (interactive function explorer): {"type":"interactive_widget","title":"...","data":{"widget_type":"function_explorer","variable":"<X_AXIS_SYM>","discrete":false,"x_label":"<X name>","y_label":"<Y name>","expression":"<RHS_formula_of_variable>","domain":{"min":<num>,"max":<num>},"parameters":[{"id":"<sym>","label":"<name>","default":<num>,"min":<num>,"max":<num>,"step":<num>}]}}\n'
                'Optional fields ONLY when needed: "x_unit","y_unit","constants":{"<sym>":{"value":<num>,"unit":"..."}},"derived_values":[{"label":"...","expr":"<RHS_formula>","unit":"..."}],"selected_points":[{"label":"...","x":<num>}],"assumptions":["..."]\n'
                'Rules: RHS formula only (no "="). Built-in functions: sin, cos, tan, exp, log, sqrt, normpdf(x,mu,sigma), normal_cdf(x,mu,sigma), exponential_pdf(x,lam), exponential_cdf(x,lam), poisson_pmf(k,lam), poisson_cdf(k,lam), binomial_pmf(k,n,p), binomial_cdf(k,n,p), geometric_pmf(k,p), geometric_cdf(k,p), factorial(n), comb(n,k). Set "discrete":true for discrete integer-k PMFs/CDFs/sequences, choosing domain bounds matching mathematical support, parameters, and tail coverage. NEVER list `variable` in `parameters` or built-ins (e,pi) in `constants`.'
            ),
            "math_graph": (
                'Schema (mathematical curve or discrete stem/comparison plot): {"type":"math_graph","title":"...","data":{"variable":"<sym>","discrete":false,"x_label":"<name>","y_label":"<name>","x_min":<num>,"x_max":<num>,"constants":{"<sym>":<num>},"source_note":"...","expressions":[{"expr":"<RHS_formula>","label":"<name>","discrete":false}]}}\n'
                'Rules for math_graph: `variable` MUST be ONE plain symbol ("x" for continuous, "k" or "n" for discrete). Built-in functions: poisson_pmf(k, lam), poisson_cdf(k, lam), binomial_pmf(k, n, p), binomial_cdf(k, n, p), geometric_pmf(k, p), geometric_cdf(k, p), normpdf(x, mu, sigma), normal_cdf(x, mu, sigma), exponential_pdf(x, lam), exponential_cdf(x, lam), factorial(n), comb(n, k). Choose domain [x_min, x_max] from the actual mathematical support, user limits, and parameter values (NEVER arbitrary hardcoded [0..15]). For discrete series/PMFs/CDFs/sequences set `"discrete": true` (per-series or top-level; mixed discrete+continuous comparisons allowed). Declare every non-variable symbol in "constants".'
            ),
            "bar_chart": (
                'Schema (bar chart): {"type":"bar_chart","title":"...","data":{"labels":["Cat A","Cat B"],"unit":"...","source_note":"...","illustrative":false,"series":[{"name":"Series 1","values":[10,20]}]}}'
            ),
            "line_chart": (
                'Schema (time-series / data line chart): {"type":"line_chart","title":"...","data":{"labels":["2021","2022"],"unit":"...","source_note":"...","illustrative":false,"series":[{"name":"Series 1","values":[10,20]}]}}'
            ),
            "pie_chart": (
                'Schema (proportional pie chart): {"type":"pie_chart","title":"...","data":{"labels":["Part A","Part B"],"unit":"%","illustrative":false,"series":[{"name":"Share","values":[60,40]}]}}'
            ),
            "donut_chart": (
                'Schema (proportional donut chart): {"type":"donut_chart","title":"...","data":{"labels":["Part A","Part B"],"unit":"%","illustrative":false,"series":[{"name":"Share","values":[60,40]}]}}'
            ),
            "scatter_plot": (
                'Schema (scatter correlation plot): {"type":"scatter_plot","title":"...","data":{"x_label":"...","y_label":"...","unit":"...","illustrative":false,"series":[{"name":"Observations","values":[{"x":1,"y":2},{"x":3,"y":5}]}]}}'
            ),
            "histogram": (
                'Schema (frequency histogram): {"type":"histogram","title":"...","data":{"labels":["0-10","10-20"],"unit":"count","illustrative":false,"series":[{"name":"Frequency","values":[4,11]}]}}'
            ),
            "flowchart": (
                'Schema (process flowchart): {"type":"flowchart","title":"...","data":{"direction":"TD","groups":[{"id":"g1","label":"Phase 1"}],"nodes":[{"id":"n1","label":"Clear concise step","shape":"pill|rect|diamond","group":"g1"}],"edges":[{"from":"n1","to":"n2","label":"condition"}]}}'
            ),
            "educational_diagram": (
                'Schema (diagram / concept map / schematic): {"type":"educational_diagram","title":"...","data":{"kind":"concept_map|schematic|block_diagram|architecture|process|array|bst|avl_tree|linked_list|stack|queue|graph|pipeline|hash_table|memory_hierarchy","values":[...],"items":[...],"nodes":[{"id":"n1","label":"..."}],"edges":[{"from":"n1","to":"n2","label":""}]}}'
            ),
            "comparison": (
                'Schema (structured comparison): {"type":"comparison","title":"...","data":{"title":"...","summary":"...","items":[{"title":"Option A","badge":"...","attributes":{"Key":"Val"},"pros":["..."],"cons":["..."]}]}}'
            ),
            "quiz": (
                'Schema (quiz): {"type":"quiz","title":"...","data":{"title":"...","questions":[{"question":"...","type":"mcq","options":["A","B","C"],"correct_index":0,"explanation":"..."}]}}'
            ),
            "flashcards": (
                'Schema (flashcards): {"type":"flashcards","title":"...","data":{"title":"...","cards":[{"front":"...","back":"...","hint":"..."}]}}'
            ),
        }

        specs: list[str] = []
        if exact_req:
            key = "function_explorer" if (exact_req in ("interactive_widget", "interactive_demo", "interactive_calculator", "function_explorer") or wants_interactive and exact_req == "math_graph") else exact_req
            if key in SCHEMA_BANK:
                specs.append(SCHEMA_BANK[key])
        elif family_req:
            if family_req in (
                VisualizationFamily.PROBABILITY_DISTRIBUTION,
                VisualizationFamily.CONTINUOUS_FUNCTION,
                VisualizationFamily.DISCRETE_SEQUENCE,
            ):
                specs.append(SCHEMA_BANK["function_explorer" if wants_interactive else "math_graph"])
            elif family_req == VisualizationFamily.CATEGORICAL_COMPARISON:
                specs.append(SCHEMA_BANK["bar_chart"])
            elif family_req == VisualizationFamily.TIME_SERIES:
                specs.append(SCHEMA_BANK["line_chart"])
            elif family_req == VisualizationFamily.PROPORTIONAL_BREAKDOWN:
                specs.append(SCHEMA_BANK["pie_chart"])
                specs.append(SCHEMA_BANK["donut_chart"])
            elif family_req == VisualizationFamily.CORRELATION_SCATTER:
                specs.append(SCHEMA_BANK["scatter_plot"])
            elif family_req == VisualizationFamily.FREQUENCY_DISTRIBUTION:
                specs.append(SCHEMA_BANK["histogram"])
            elif family_req == VisualizationFamily.PROCESS_FLOWCHART:
                specs.append(SCHEMA_BANK["flowchart"])
            elif family_req in (VisualizationFamily.STRUCTURAL_DIAGRAM, VisualizationFamily.HIERARCHICAL_DIAGRAM):
                specs.append(SCHEMA_BANK["educational_diagram"])
                specs.append(SCHEMA_BANK["flowchart"])
            elif family_req in (VisualizationFamily.INTERACTIVE_EXPLORER, VisualizationFamily.EDUCATIONAL_SIMULATION):
                specs.append(SCHEMA_BANK["function_explorer"])

        if not specs:
            if wants_interactive:
                specs.append(SCHEMA_BANK["function_explorer"])
            if DeliverableType.MATHEMATICAL_GRAPH in deliv_types and not wants_interactive:
                specs.append(SCHEMA_BANK["math_graph"])
            if DeliverableType.DATA_CHART in deliv_types:
                specs.extend([SCHEMA_BANK["bar_chart"], SCHEMA_BANK["line_chart"], SCHEMA_BANK["pie_chart"], SCHEMA_BANK["scatter_plot"], SCHEMA_BANK["histogram"]])
            if DeliverableType.FLOWCHART in deliv_types:
                specs.append(SCHEMA_BANK["flowchart"])
            if DeliverableType.DIAGRAM in deliv_types:
                # Open educational/conceptual illustration: allow concept/block diagrams, flowcharts, math plots, or comparisons
                specs.extend([SCHEMA_BANK["educational_diagram"], SCHEMA_BANK["flowchart"], SCHEMA_BANK["math_graph"], SCHEMA_BANK["comparison"]])
            if DeliverableType.COMPARISON in deliv_types:
                specs.append(SCHEMA_BANK["comparison"])
            if DeliverableType.QUIZ in deliv_types:
                specs.append(SCHEMA_BANK["quiz"])
            if DeliverableType.FLASHCARDS in deliv_types:
                specs.append(SCHEMA_BANK["flashcards"])

        if not specs:
            specs.append(
                'Schema: single component dict matching the exact relationship (bar_chart, line_chart, pie_chart, scatter_plot, histogram, math_graph, interactive_widget function_explorer, flowchart, educational_diagram, or comparison).'
            )
        return specs


    def _build_visual_schema_prompt(
        self,
        command: str,
        contract: TaskContract,
        subj: str,
        combined_context: str = "",
        history_messages: list[dict[str, str]] | None = None,
    ) -> str:
        """Build a concise, non-topic-biased schema specification prompt constrained to contract requirements."""
        specs = self._schema_snippets_for_contract(contract)
        primary_dv = contract.primary_visual_deliverable() if hasattr(contract, "primary_visual_deliverable") else None
        vis_meta = getattr(contract, "visualization", {}) or {}

        ground_lines: list[str] = []
        exact_req = (primary_dv.exact_component_type if primary_dv else "") or str(vis_meta.get("exact_component_type") or "")
        family_req = (primary_dv.visualization_family if primary_dv else "") or str(vis_meta.get("family") or "")
        provenance = (primary_dv.source_provenance if primary_dv else "") or str(vis_meta.get("source_provenance") or "")
        eq_or_data = (primary_dv.equation_or_dataset if primary_dv and primary_dv.equation_or_dataset != "" else "") or vis_meta.get("equation_or_dataset")
        labels_units = (primary_dv.required_labels_units if primary_dv else []) or list(vis_meta.get("required_labels_units") or [])

        if exact_req:
            ground_lines.append(f"REQUIRED COMPONENT TYPE: {exact_req} (do NOT substitute any other type).")
        if family_req:
            ground_lines.append(f"VISUALIZATION FAMILY: {family_req}.")
        if eq_or_data:
            eq_str = json.dumps(eq_or_data, ensure_ascii=False) if isinstance(eq_or_data, (dict, list)) else str(eq_or_data)
            ground_lines.append(f"SUPPLIED EQUATION / DATA TO PRESERVE EXACTLY: {eq_str[:600]}")
        if labels_units:
            if isinstance(labels_units, dict):
                lu_items = [f"{k}={v}" for k, v in list(labels_units.items())[:10]]
            else:
                lu_items = [str(x) for x in list(labels_units)[:10]]
            ground_lines.append(f"REQUIRED LABELS / UNITS: {', '.join(lu_items)}")
        req_cons = dict(getattr(contract, "constraints", {}) or {})
        rank_crit = str(req_cons.get("ranking_criterion") or "").strip()
        plot_qty = str(req_cons.get("plotted_quantity") or "").strip()
        ref_period = str(req_cons.get("reference_period") or "").strip()
        if rank_crit or plot_qty:
            ground_lines.append(
                "DATASET SEMANTICS: "
                + (f"Select/rank entities by `{rank_crit}`. " if rank_crit else "")
                + (f"Plot values strictly for `{plot_qty}` (NEVER plot `{rank_crit}` numbers as `{plot_qty}`). " if plot_qty else "")
                + (f"Reference period: `{ref_period}`." if ref_period else "")
            )
        if provenance == "user_supplied":
            ground_lines.append("PROVENANCE: Use ONLY the user-supplied categories, ordering, and numbers. Never invent extra series or replace missing values with demo waves.")
        elif provenance == "attached_file":
            ground_lines.append("PROVENANCE: Use ONLY verified figures from the attached context below.")
        elif provenance == "illustrative_example":
            ground_lines.append("PROVENANCE: Set \"illustrative\": true and clearly label the chart as illustrative.")
        elif provenance == "vault_grounded":
            ground_lines.append("PROVENANCE: Use figures from the Knowledge Vault context below and set \"source_note\" citing the file.")
        elif provenance == "model_estimated_historical":
            ground_lines.append(
                "PROVENANCE: Use well-known historical reference figures, preserve exact ranking criterion vs plotted metric "
                "(e.g. ranking top economies by nominal GDP while plotting Population), set \"illustrative\": false, and populate "
                "\"source_note\" transparently (e.g. \"Model-estimated historical reference (~2023-2024); ranking vs plotted metric noted\")."
            )
        elif provenance == "unavailable_offline":
            ground_lines.append("PROVENANCE: Never fabricate real-time/volatile statistics.")
        if family_req == VisualizationFamily.PROBABILITY_DISTRIBUTION:
            ground_lines.append(
                "MATHEMATICS GUIDANCE: Match discrete vs continuous semantics accurately. "
                "For discrete PMFs/CDFs (Poisson, Binomial, Geometric), set \"discrete\": true (or per-series \"discrete\": true when comparing discrete+continuous) "
                "and choose integer domain bounds from the mathematical support and parameter values so meaningful probability mass (>=99%) and peaks are visible "
                "(e.g., Binomial [0, n], Geometric [1, max(8, ceil(4/p))], Poisson [max(0, floor(lam-4*sqrt(lam))), ceil(lam+4*sqrt(lam))]). "
                "For continuous PDFs/CDFs (Normal/Gaussian, Exponential), set \"discrete\": false and cover >=99% mass/tail support "
                "(e.g., Normal [mu - 4*sigma, mu + 4*sigma], Exponential [0, max(1, ceil(5/lam))]). Never apply an arbitrary fixed [0..15] domain."
            )
        elif family_req == VisualizationFamily.DISCRETE_SEQUENCE:
            ground_lines.append(
                "MATHEMATICS GUIDANCE: Discrete mathematical sequences or step-valued signals MUST set \"discrete\": true "
                "with integer domain matching the requested or informative range of n/k."
            )

        hist_tail = ""
        if history_messages and getattr(contract, "resolved_context_topic", ""):
            last_turns = "\n".join(f"{m['role'].upper()}: {m['content'][:160]}" for m in history_messages[-3:])
            hist_tail = f"\nOPTIONAL PRIOR CONTEXT (ONLY if referenced by REQUEST):\n{last_turns}"
        ref_tail = ""
        if combined_context:
            if getattr(contract, "resolved_context_topic", ""):
                ref_tail = f"\n{combined_context}"
            else:
                # For explicit new visual topics, retain attachment/memory data ONLY — exclude prior conversation components so previous charts never hijack the new topic.
                filtered_blocks = [
                    blk for blk in combined_context.split("\n\n")
                    if blk.strip() and not blk.strip().startswith("[RECENT CONVERSATION ARTIFACTS")
                ]
                if filtered_blocks:
                    ref_tail = "\n" + "\n\n".join(filtered_blocks)
        ground_tail = ("\n" + "\n".join(ground_lines)) if ground_lines else ""
        return (
            f"PRIMARY REQUEST ({subj}): {command}\n"
            f"Design ONLY the visualization matching the PRIMARY REQUEST above.{ground_tail}\n"
            "Output minified single-line JSON (NO extra whitespace or newlines) matching:\n"
            + "\n".join(specs)
            + ref_tail
            + hist_tail
        )


    @staticmethod
    def _attach_and_emit_component(
        ctx: _ExecutionContext,
        comp: dict[str, Any],
        msg_id: str,
        emit: Callable[[dict[str, Any]], None],
    ) -> bool:
        """Assign a deterministic component_id, deduplicate by content, append to ctx, and emit."""
        if not isinstance(comp, dict) or not comp.get("type"):
            return False
        def _sig(c: dict[str, Any]) -> tuple[str, str, str]:
            return (
                str(c.get("type") or ""),
                str(c.get("title") or ""),
                json.dumps(c.get("data") or {}, sort_keys=True, default=str),
            )
        new_sig = _sig(comp)
        if any(_sig(existing) == new_sig for existing in ctx.components if isinstance(existing, dict)):
            return False
        if not comp.get("component_id"):
            comp["component_id"] = f"cmp-{ctx.task_id}-{len(ctx.components) + 1}"
        ctx.components.append(comp)
        emit({"type": "visual_component", "component": comp, "message_id": msg_id})
        return True


    def _validate_and_emit_visual_blocks(
        self,
        blocks: list[Any],
        ctx: _ExecutionContext,
        step_records: list[dict[str, Any]],
        raw_candidates: list[dict[str, Any]],
        msg_id: str,
        emit: Callable[[dict[str, Any]], None],
        contract: TaskContract | None = None,
    ) -> list[str]:
        """Validate candidate blocks structurally via `visualizer` AND semantically via contract alignment before emitting."""
        errs: list[str] = []
        req_vis = (
            [d for d in (contract.deliverables or []) if d.required and d.type in VISUAL_DELIVERABLE_TYPES]
            if contract is not None else []
        )
        primary_dv = (
            contract.primary_visual_deliverable()
            if (contract is not None and hasattr(contract, "primary_visual_deliverable"))
            else None
        )
        for cand in blocks:
            if not isinstance(cand, dict):
                continue
            raw_candidates.append(cand)
            st = time.perf_counter()
            t_res = self.tools.execute("visualizer", {"action": "validate_component", "component": cand})
            if not t_res.success:
                norm_cand = self._normalize_visual_candidate(cand)
                if norm_cand != cand:
                    t_res_norm = self.tools.execute("visualizer", {"action": "validate_component", "component": norm_cand})
                    if t_res_norm.success:
                        t_res = t_res_norm
            dur_ms = int((time.perf_counter() - st) * 1000)
            emitted_here = False
            step_ok = t_res.success
            step_err = t_res.error or ""
            step_verified = t_res.verified
            if t_res.success:
                comps = (t_res.data or {}).get("components") or (
                    [t_res.data["component"]] if (t_res.data or {}).get("component") else []
                )
                for comp in comps:
                    align_ok = True
                    align_reason = ""
                    if contract is not None:
                        if req_vis:
                            align_ok = False
                            reasons: list[str] = []
                            for dv in req_vis:
                                ok_a, r_a = verify_visual_contract_alignment(comp, dv, contract)
                                if ok_a:
                                    align_ok = True
                                    break
                                if r_a:
                                    reasons.append(r_a)
                            if not align_ok:
                                align_reason = reasons[0] if reasons else "Component does not match requested visualization contract."
                        else:
                            align_ok, align_reason = verify_visual_contract_alignment(comp, primary_dv, contract)
                    if not align_ok:
                        step_ok = False
                        step_verified = False
                        step_err = align_reason
                        errs.append(align_reason)
                        continue
                    if self._attach_and_emit_component(ctx, comp, msg_id, emit):
                        emitted_here = True
            elif t_res.error:
                errs.append(str(t_res.error))
            step_records.append({
                "step_number": len(step_records) + 1,
                "tool_name": "visualizer",
                "params": {"action": "validate_component", "type": cand.get("type"), "title": cand.get("title")},
                "success": step_ok and (emitted_here or not t_res.success),
                "output": (t_res.output or "") if step_ok else "",
                "error": step_err,
                "duration_ms": dur_ms,
                "data": t_res.data or {},
                "verified": bool(step_verified and step_ok),
            })
        return errs


    def _synthesize_visual_via_ai(
        self,
        *,
        command: str,
        contract: TaskContract,
        subj: str,
        combined_context: str,
        history_messages: list[dict[str, str]] | None,
        ctx: _ExecutionContext,
        step_records: list[dict[str, Any]],
        raw_candidates: list[dict[str, Any]],
        msg_id: str,
        emit: Callable[[dict[str, Any]], None],
    ) -> None:
        """
        Primary AI-directed runtime specification synthesis (1 primary attempt;
        shared single repair pass handled deterministically/via Pass B in `_recover_visual_deliverables`):
        1. Contract-constrained JSON schema prompt
        2. Real `visualizer` structural validation + `verify_visual_contract_alignment`
        """
        from models.base_client import parse_llm_json_response

        if ctx.cancel_event.is_set() or ctx.components:
            return

        base_prompt = self._build_visual_schema_prompt(command, contract, subj, combined_context, history_messages)
        sys_json = "Return ONLY a single-line minified valid JSON object matching the schema. Zero whitespace formatting, zero prose."
        errs: list[str] = []
        last_bad_json = ""

        ctx.inference_calls += 1
        from core.task_graph import VISUAL_SPEC_JSON_SCHEMA
        try:
            jr_raw = self.inference.generate_json(
                prompt=base_prompt,
                system_prompt=sys_json,
                max_tokens=950,
                cancel_event=ctx.cancel_event,
                json_schema=VISUAL_SPEC_JSON_SCHEMA,
            )
        except TypeError:
            jr_raw = self.inference.generate_json(
                prompt=base_prompt,
                system_prompt=sys_json,
                max_tokens=950,
                cancel_event=ctx.cancel_event,
            )
        jr = parse_llm_json_response(jr_raw)
        ctx.total_tokens += jr.tokens_used
        if jr.user_cancelled or ctx.cancel_event.is_set():
            return

        if not jr.success or jr.parsed is None:
            errs = [jr.error or "Model returned invalid JSON."]
            last_bad_json = str(getattr(jr_raw, "text", "") or "")
        else:
            parsed = jr.parsed
            if isinstance(parsed, dict) and isinstance(parsed.get("blocks"), list):
                blocks = parsed["blocks"]
            elif isinstance(parsed, dict) and parsed.get("type"):
                blocks = [parsed]
            elif isinstance(parsed, list):
                blocks = parsed
            else:
                blocks = []

            if blocks:
                last_bad_json = json.dumps(parsed, default=str)[:1200]
                errs = self._validate_and_emit_visual_blocks(
                    blocks, ctx, step_records, raw_candidates, msg_id, emit, contract=contract,
                )
            else:
                errs = ["Model JSON contained no valid visual blocks."]
                last_bad_json = json.dumps(parsed, default=str)[:800]

        if not ctx.components and errs:
            # Ensure `_recover_visual_deliverables` has full diagnostic error context even if JSON parsing failed
            has_err_rec = any(s.get("error") for s in step_records)
            if not has_err_rec:
                step_records.append({
                    "step_number": len(step_records) + 1,
                    "tool_name": "visualizer_synthesis",
                    "params": {"action": "generate_json", "subject": subj},
                    "success": False,
                    "output": "",
                    "error": "; ".join(errs),
                    "duration_ms": 0,
                    "data": {"raw_preview": last_bad_json[:500]},
                    "verified": False,
                })


    @staticmethod
    def _inspect_visual_deliverables(
        contract: TaskContract,
        components: list[dict[str, Any]],
    ) -> tuple[list[str], bool]:
        """Return (missing_required_visual_deliverables, has_verified_interactive_component)."""
        valid_comps = [c for c in (components or []) if _component_has_valid_payload(c)]
        missing: list[str] = []
        for dv in (contract.deliverables or []):
            if dv.required and dv.type in VISUAL_DELIVERABLE_TYPES:
                if not any(verify_visual_contract_alignment(c, dv, contract)[0] for c in valid_comps):
                    missing.append(dv.type)
        has_interactive = any(
            DeliverableType.INTERACTIVE_WIDGET in get_component_capabilities(c)
            and normalize_component_type(c.get("type")) in ("interactive_widget", "interactive_demo", "interactive_calculator", "quiz", "flashcards")
            and verify_visual_contract_alignment(c, None, contract)[0]
            for c in valid_comps
        )
        return missing, has_interactive


    @staticmethod
    def _symbol_matches_axis_label(sym: str, axis_label: str) -> bool:
        """True if single/short variable symbol reasonably denotes the named axis quantity (e.g. 'V' <-> 'Volume (L)')."""
        s = (sym or "").strip()
        lbl = (axis_label or "").strip()
        if not s or not lbl:
            return False
        s_low = s.lower()
        # Explicit notation like "Volume (V)" or "(V)" or leading word starting with symbol
        if re.search(rf"\(\s*{re.escape(s)}\s*\)", lbl):
            return True
        if len(s) == 1:
            first_word = re.match(r"^([A-Za-z]+)", lbl)
            if first_word and first_word.group(1)[0].lower() == s_low:
                return True
        return bool(re.search(rf"\b{re.escape(s_low)}\b", lbl.lower()))


    @classmethod
    def _normalize_visual_candidate(cls, rc: dict[str, Any]) -> dict[str, Any]:
        """Deterministically repair structural omissions/symbol mismatches in raw AI visual candidates without topic heuristics."""
        cand = dict(rc)
        d = dict(cand.get("data") or {}) if isinstance(cand.get("data"), dict) else {}
        for _fk in (
            "kind", "diagram_type", "nodes", "edges", "blocks", "concepts", "elements",
            "steps", "items", "values", "levels", "series", "expressions", "expression",
            "x_min", "x_max", "variable", "groups", "mermaid", "connections", "links",
        ):
            if _fk not in d and _fk in cand:
                d[_fk] = cand[_fk]
        raw_type = cand.get("type")
        if not raw_type:
            if d.get("kind") or d.get("diagram_type") or d.get("nodes") or d.get("blocks") or d.get("concepts"):
                raw_type = "educational_diagram"
            elif d.get("expressions") or d.get("expression"):
                raw_type = "interactive_widget" if d.get("parameters") else "math_graph"
        cand_type = normalize_component_type(raw_type)
        cand["type"] = cand_type
        if cand_type in ("interactive_widget", "interactive_demo"):
            tpl = str(d.get("widget_type") or d.get("template") or "").strip().lower()
            if not tpl and (d.get("expression") or d.get("expressions")):
                tpl = "function_explorer"
                d["widget_type"] = tpl
                d["template"] = tpl
            if tpl == "function_explorer":

                var_sym = str(d.get("variable") or "x").strip() or "x"
                d.setdefault("domain", {"min": -10.0, "max": 10.0})
                d.setdefault("sample_count", 240)
                expr_txt = str(d.get("expression") or "").strip()
                if not expr_txt and isinstance(d.get("expressions"), list) and d["expressions"]:
                    first_e = d["expressions"][0]
                    expr_txt = str(first_e.get("expr") if isinstance(first_e, dict) else first_e or "").strip()
                    if expr_txt:
                        d["expression"] = expr_txt

                # Collect expression identifiers from RHS only (strip optional 'f(u) =' LHS and scientific notation exponents)
                rhs_txt = re.sub(r"^\s*[A-Za-z_][A-Za-z0-9_]{0,15}(?:\s*\([^)]*\))?\s*=\s*", "", expr_txt)
                rhs_no_sci = _SCI_NOT_RE.sub("0", rhs_txt)
                toks = re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\b", rhs_no_sci)
                known_builtins = _SAFE_FUNCS.keys() | _SAFE_CONSTS.keys()
                expr_syms: list[str] = []
                for t in toks:
                    if t not in known_builtins and t not in expr_syms:
                        expr_syms.append(t)

                raw_params = [p for p in (d.get("parameters") or []) if isinstance(p, dict) and str(p.get("id") or "").strip()]
                param_ids = {str(p["id"]).strip() for p in raw_params}
                raw_consts = dict(d.get("constants")) if isinstance(d.get("constants"), dict) else {}
                # Strip built-in math constants accidentally placed in constants dict
                for k in list(raw_consts.keys()):
                    if str(k).strip().lower() in _SAFE_CONSTS:
                        raw_consts.pop(k, None)
                if raw_consts != (d.get("constants") or {}):
                    d["constants"] = raw_consts
                const_keys = {str(k).strip() for k in raw_consts.keys()}

                # Reconcile variable mismatch ONLY when expression clearly uses another single free/axis-aligned variable
                # and does NOT flip an already x_label-matched independent symbol onto a y_label-matched symbol.
                if expr_syms and var_sym not in expr_syms:
                    x_lbl = str(d.get("x_label") or "").strip()
                    y_lbl = str(d.get("y_label") or "").strip()
                    undeclared = [s for s in expr_syms if s not in param_ids and s not in const_keys]
                    candidate_var = ""
                    if len(undeclared) == 1:
                        u = undeclared[0]
                        if not (cls._symbol_matches_axis_label(u, y_lbl) and cls._symbol_matches_axis_label(var_sym, x_lbl)):
                            candidate_var = u
                    elif not undeclared:
                        axis_hits = [
                            s for s in expr_syms
                            if cls._symbol_matches_axis_label(s, x_lbl) and not cls._symbol_matches_axis_label(s, y_lbl)
                        ]
                        if len(axis_hits) == 1 and (var_sym not in expr_syms):
                            candidate_var = axis_hits[0]
                    if candidate_var:
                        var_sym = candidate_var

                # Ensure var_sym itself is never duplicated in parameters
                if raw_params:
                    filtered_params = [p for p in raw_params if str(p.get("id")).strip() != var_sym]
                    if len(filtered_params) != len(raw_params):
                        d["parameters"] = filtered_params
                        if isinstance(d.get("params"), dict):
                            d["params"] = {k: v for k, v in d["params"].items() if k != var_sym}
                        param_ids = {str(p["id"]).strip() for p in filtered_params}

                d["variable"] = var_sym
                if expr_txt and not d.get("parameters"):
                    known = known_builtins | {var_sym} | const_keys
                    # Only auto-synthesize sliders for concise 1-2 char math parameter identifiers (never multi-char typos)
                    syms = [s for s in expr_syms if s not in known and len(s) <= 2 and s.isalpha()][:6]
                    if syms:
                        d["parameters"] = [
                            {"id": s, "label": f"Parameter {s}", "default": 1.0 if s != "c" else 0.0, "min": -5.0, "max": 5.0, "step": 0.1}
                            for s in syms
                        ]
                        d["params"] = {p["id"]: p["default"] for p in d["parameters"]}
        elif cand_type == "math_graph":
            if not d.get("expressions") and d.get("expression"):
                d["expressions"] = [{"expr": str(d["expression"]), "label": str(d.get("y_label") or cand.get("title") or "Curve")}]
            if isinstance(d.get("domain"), dict):
                dom = d["domain"]
                if "min" in dom and "x_min" not in d:
                    d["x_min"] = dom["min"]
                if "max" in dom and "x_max" not in d:
                    d["x_max"] = dom["max"]
            cleaned_consts: dict[str, Any] = {}
            if isinstance(d.get("constants"), dict):
                # Case-sensitive check: drop lowercase Euler 'e'/'pi'/'tau' only; preserve uppercase physics symbol 'E'
                cleaned_consts = {
                    k: v
                    for k, v in d["constants"].items()
                    if str(k).strip() not in _SAFE_CONSTS
                }
            # Do NOT silently fabricate const=1.0 for undeclared/typo symbols; let validation report them honestly.
            if cleaned_consts or isinstance(d.get("constants"), dict):
                d["constants"] = cleaned_consts
        elif cand_type in ("bar_chart", "line_chart", "pie_chart", "donut_chart", "histogram"):
            if not d.get("labels") and isinstance(d.get("categories"), list):
                d["labels"] = d["categories"]
            if not d.get("series") and isinstance(d.get("values"), list):
                d["series"] = [{"name": str(d.get("y_label") or d.get("unit") or cand.get("title") or "Values"), "values": d["values"]}]
        elif cand_type == "scatter_plot":
            if not d.get("series") and isinstance(d.get("points"), list):
                d["series"] = [{"name": str(cand.get("title") or "Data"), "values": d["points"]}]
        elif cand_type == "flowchart":
            if (not d.get("nodes")) and isinstance(d.get("mermaid"), str):
                parsed_fc = parse_mermaid_to_flowchart_spec(d["mermaid"])
                if parsed_fc and isinstance(parsed_fc.get("data"), dict):
                    d = parsed_fc["data"]
            coerced_nodes, coerced_edges = coerce_diagram_nodes_and_edges(d, ctype="flowchart")
            if coerced_nodes:
                d["nodes"] = coerced_nodes
            if coerced_edges:
                d["edges"] = coerced_edges
        elif cand_type == "educational_diagram":
            d["kind"] = normalize_diagram_kind(d.get("kind") or d.get("diagram_type") or "concept_map")
            coerced_nodes, coerced_edges = coerce_diagram_nodes_and_edges(d, ctype="educational_diagram")
            if coerced_nodes:
                d["nodes"] = coerced_nodes
            if coerced_edges:
                d["edges"] = coerced_edges
        cand["data"] = d
        return cand


    @staticmethod
    def _component_matches_contract(comp: dict[str, Any], contract: TaskContract) -> tuple[bool, str]:
        """Check whether a structurally valid component matches at least one required visual deliverable or contract constraints."""
        req_vis = [d for d in (contract.deliverables or []) if d.required and d.type in VISUAL_DELIVERABLE_TYPES]
        if not req_vis:
            primary_dv = contract.primary_visual_deliverable() if hasattr(contract, "primary_visual_deliverable") else None
            return verify_visual_contract_alignment(comp, primary_dv, contract)
        last_err = ""
        for dv in req_vis:
            ok, reason = verify_visual_contract_alignment(comp, dv, contract)
            if ok:
                return True, "OK"
            if reason:
                last_err = reason
        return False, last_err or "Component does not satisfy requested visualization contract."


    def _recover_visual_deliverables(
        self,
        command: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        step_records: list[dict[str, Any]],
        raw_candidates: list[dict[str, Any]],
        msg_id: str,
        emit: Callable[[dict[str, Any]], None],
    ) -> None:
        """
        Bounded two-step component recovery:
          1. Normalize incomplete fields / defaults deterministically and re-validate + verify alignment.
          2. Run at most 1 shared structured JSON repair synthesis via local model (`ctx.visual_repairs_used < 1`)
             strictly constrained to the requested visualization contract schema.
        Never substitutes an unrelated chart family or fakes passing components.
        """
        missing, _ = self._inspect_visual_deliverables(contract, ctx.components)
        if ctx.components and not missing:
            return

        # Pass A: Deterministic normalization of malformed raw candidates (must satisfy contract alignment too!)
        for rc in raw_candidates[:6]:
            if not isinstance(rc, dict):
                continue
            cand = self._normalize_visual_candidate(rc)
            ok_r, clean_r, _ = validate_visual_component(cand)
            if ok_r:
                ok_a, _ = self._component_matches_contract(clean_r, contract)
                if ok_a:
                    self._attach_and_emit_component(ctx, clean_r, msg_id, emit)

        missing, _ = self._inspect_visual_deliverables(contract, ctx.components)
        if ctx.components and not missing:
            self._push_activity(ctx, emit, "Recovered incomplete visual schema deterministically", "completed")
            return

        missing, _ = self._inspect_visual_deliverables(contract, ctx.components)
        if (ctx.components and not missing) or ctx.cancel_event.is_set() or ctx.visual_repairs_used >= 1:
            return

        # Pass B: Shared single bounded JSON schema repair attempt via local LLM
        ctx.visual_repairs_used += 1
        self._push_activity(ctx, emit, f"Repairing missing deliverable(s): {', '.join(missing or ['visual'])}...", "running")
        from models.base_client import parse_llm_json_response

        ctx.inference_calls += 1
        resolved_subject = (
            getattr(contract, "resolved_context_topic", "")
            or getattr(contract, "topic", "")
            or command
        )
        last_vis_err = next(
            (str(s.get("error") or "") for s in reversed(step_records) if s.get("error")),
            "",
        )
        last_draft_str = json.dumps(raw_candidates[-1], default=str)[:900] if raw_candidates else ""
        schema_lines = self._schema_snippets_for_contract(contract)
        rep_schema = "\n".join(schema_lines)
        primary_dv = contract.primary_visual_deliverable() if hasattr(contract, "primary_visual_deliverable") else None
        vis_meta = getattr(contract, "visualization", {}) or {}
        eq_or_data = (primary_dv.equation_or_dataset if primary_dv and primary_dv.equation_or_dataset != "" else "") or vis_meta.get("equation_or_dataset")
        exact_req = (primary_dv.exact_component_type if primary_dv else "") or str(vis_meta.get("exact_component_type") or "")
        family_req = (primary_dv.visualization_family if primary_dv else "") or str(vis_meta.get("family") or "")

        is_math_schema = any(s for s in schema_lines if "function_explorer" in s or "math_graph" in s)
        math_err_hint = (
            "Fix cleanly: express y_label ONLY in terms of the horizontal x_label input symbol `variable` "
            "(NEVER put the dependent y-axis symbol inside `expression` or `derived_values`, and NEVER list `variable` in `parameters`).\n"
            if is_math_schema else
            "Fix cleanly: strictly follow the exact requested component type, categories, values, labels, and structure above.\n"
        )
        repair_prompt = (
            f"USER REQUEST: {command}\n"
            f"RESOLVED SUBJECT: {resolved_subject}\n"
            f"MISSING DELIVERABLES: {missing or [d.type for d in contract.deliverables]}\n"
            + (f"REQUIRED COMPONENT TYPE: {exact_req}\n" if exact_req else "")
            + (f"VISUALIZATION FAMILY: {family_req}\n" if family_req else "")
            + (f"SUPPLIED EQUATION / DATA TO PRESERVE: {json.dumps(eq_or_data, ensure_ascii=False)[:500]}\n" if eq_or_data else "")
            + (f"PREVIOUS DRAFT: {last_draft_str}\n" if last_draft_str else "")
            + (f"PREVIOUS VALIDATION ERROR: {last_vis_err}\n{math_err_hint}" if last_vis_err else "")
            + 'Return ONLY a JSON object matching {"version": 1, "blocks": [ ... ]}.\n'
            "Allowed schema for this repair:\n"
            + rep_schema
        )
        rep = self.inference.generate_json(
            prompt=repair_prompt,
            system_prompt="Return strict schema-valid ARIA Canvas JSON blocks only.",
            cancel_event=ctx.cancel_event,
        )
        jr = parse_llm_json_response(rep)
        ctx.total_tokens += jr.tokens_used
        parsed = jr.parsed if isinstance(jr.parsed, dict) else None
        added_rep = False
        errs_rep: list[str] = []
        valid_blk: list[dict[str, Any]] = []
        if parsed:
            raw_rep_blocks = (
                parsed.get("blocks")
                if isinstance(parsed.get("blocks"), list)
                else ([parsed] if parsed.get("type") else [])
            )
            for rb in raw_rep_blocks[:4]:
                if not isinstance(rb, dict):
                    continue
                ok_r, clean_r, err_r = validate_visual_component(rb)
                if not ok_r:
                    norm_rb = self._normalize_visual_candidate(rb)
                    ok_r, clean_r, err_r = validate_visual_component(norm_rb)
                if ok_r:
                    ok_a, err_a = self._component_matches_contract(clean_r, contract)
                    if ok_a:
                        if self._attach_and_emit_component(ctx, clean_r, msg_id, emit):
                            added_rep = True
                            valid_blk.append(clean_r)
                    elif err_a:
                        errs_rep.append(err_a)
                elif err_r:
                    errs_rep.append(str(err_r))
        step_records.append({
            "step_number": len(step_records) + 1,
            "tool_name": "visualizer_recovery",
            "params": {"missing": missing},
            "success": added_rep,
            "output": f"Recovered {len(valid_blk) if added_rep else 0} valid component(s)" if added_rep else "",
            "error": "" if added_rep else ("; ".join(errs_rep) or jr.error or "Recovery synthesis produced no valid aligned component."),
            "duration_ms": 0,
            "data": {},
            "verified": added_rep,
        })


    def _execute_visual_response_pipeline(
        self,
        command: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        combined_context: str,
        emit: Callable[[dict[str, Any]], None],
        history_messages: list[dict[str, str]] | None = None,
    ) -> ExecutionResult:
        """Execute first-class visualization via `visualizer` tool + grounded educational explanation."""
        t0 = ctx.started_at
        msg_id = f"msg-{ctx.task_id}"
        step_records: list[dict[str, Any]] = []
        raw_candidates: list[dict[str, Any]] = []
        subj = contract.topic or contract.resolved_context_topic or "visualization"
        primary_dv = contract.primary_visual_deliverable() if hasattr(contract, "primary_visual_deliverable") else None
        vis_meta = getattr(contract, "visualization", {}) or {}
        provenance = (primary_dv.source_provenance if primary_dv else "") or str(vis_meta.get("source_provenance") or "")
        # Ordered empirical source resolution:
        # inline dataset -> attached tabular/doc context -> local Knowledge Vault -> qualified historical reference -> unavailable_offline
        vault_snippets: list[str] = []
        req_terms = {
            t.lower()
            for t in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", f"{subj} {command}")
            if t.lower() not in {
                "plot", "chart", "graph", "draw", "show", "create", "make", "recent",
                "latest", "current", "data", "with", "from", "the", "and", "for", "visual",
            }
        }
        needs_empirical_numbers = (
            (primary_dv.visualization_family if primary_dv else "")
            in (
                VisualizationFamily.CATEGORICAL_COMPARISON,
                VisualizationFamily.TIME_SERIES,
                VisualizationFamily.PROPORTIONAL_BREAKDOWN,
                VisualizationFamily.CORRELATION_SCATTER,
                VisualizationFamily.FREQUENCY_DISTRIBUTION,
            )
            or (primary_dv is not None and primary_dv.type == DeliverableType.DATA_CHART)
        )
        if provenance in ("reference_or_vault", "model_estimated_historical", "unavailable_offline") and not contract.canvas_hint:
            try:
                fts_hits = db.search_vault_fts(f"{subj} {command}"[:120], limit=6)
                vdocs = db.get_vault_docs_by_ids([h["id"] for h in fts_hits if h.get("id")]) if fts_hits else []
                for vr in vdocs:
                    vtxt = str(vr.get("content") or "")
                    vlow = f"{vr.get('file_name', '')} {vtxt}".lower()
                    matched_terms = sum(1 for t in req_terms if t in vlow)
                    has_nums = len(re.findall(r"\b\d+(?:\.\d+)?%?", vtxt)) >= 2
                    min_match = min(2, max(1, len(req_terms)))
                    if matched_terms >= min_match and (not needs_empirical_numbers or has_nums):
                        vault_snippets.append(f"[Vault Citation: {vr['file_name']} (p.{vr['page_num']}) | {vr['file_path']}]\n{vtxt[:900]}")
                        contract.sources.append({
                            "kind": "vault_doc",
                            "name": vr["file_name"],
                            "path": vr["file_path"],
                            "page": vr["page_num"],
                            "status": "vault",
                            "role": "input_source",
                        })
                if vault_snippets:
                    provenance = "vault_grounded"
                    combined_context = (combined_context + "\n\n" + "\n\n".join(vault_snippets)).strip()
            except Exception:
                pass
        if provenance in ("reference_or_vault", "model_estimated_historical"):
            provenance = "model_estimated_historical"
            if not any(s.get("kind") == "model_estimated_historical" for s in (contract.sources or [])):
                contract.sources.append({
                    "kind": "model_estimated_historical",
                    "name": "Model-estimated historical reference",
                    "status": "historical_reference",
                    "role": "read_only",
                    "note": "Historical figures estimated by local model (verify for real-time updates).",
                })
        if primary_dv is not None and provenance:
            primary_dv.source_provenance = provenance
        if isinstance(contract.visualization, dict) and provenance:
            contract.visualization["source_provenance"] = provenance

        has_context_numbers = bool(primary_dv and primary_dv.equation_or_dataset) or bool(vault_snippets)
        if not has_context_numbers and combined_context:
            for blk in re.split(r"\n(?=\[(?:ATTACHED\s+DOCUMENT|ATTACHED\s+FILE|USER-SELECTED|Vault\s+Citation))", combined_context, flags=re.I):
                if re.match(r"^\[(?:ATTACHED\s+DOCUMENT|ATTACHED\s+FILE|USER-SELECTED)", blk, re.I):
                    has_nums = len(re.findall(r"\b\d+(?:\.\d+)?", blk)) >= 2
                    has_term = (not req_terms) or any(t in blk.lower() for t in req_terms)
                    if has_nums and (not needs_empirical_numbers or has_term):
                        has_context_numbers = True
                        break
        offline_data_missing = bool(
            not contract.canvas_hint
            and provenance == "unavailable_offline"
            and not has_context_numbers
        )

        if offline_data_missing:
            self._push_activity(ctx, emit, f"Empirical data for {subj} unavailable offline", "completed")
            step_records.append({
                "step_number": 1,
                "tool_name": "visualizer",
                "params": {"action": "check_data_provenance", "subject": subj},
                "success": False,
                "output": "",
                "error": "Empirical real-world statistics are unavailable offline and no supplied dataset was provided.",
                "duration_ms": 0,
                "data": {"provenance": provenance},
                "verified": False,
            })
        else:
            self._push_activity(ctx, emit, f"Preparing {subj} visualization...", "running")
            emit({"type": "task_stage", "stage": "visualizing", "message": f"Synthesizing {subj} visual..."})

            # Phase 1: Produce validated Canvas component(s) via VisualizationTool
            if contract.canvas_hint:
                hint_comps = [
                    dict(c) for c in (contract.canvas_hint.get("components") or []) if isinstance(c, dict)
                ]
                if not hint_comps and isinstance(contract.canvas_hint.get("component"), dict):
                    hint_comps = [dict(contract.canvas_hint["component"])]
                for s_idx, raw_comp in enumerate(hint_comps, 1):
                    raw_candidates.append(raw_comp)
                    st = time.perf_counter()
                    t_res: ToolResult = self.tools.execute("visualizer", {"action": "validate_component", "component": raw_comp})
                    dur_ms = int((time.perf_counter() - st) * 1000)
                    emitted_hint = False
                    step_err = t_res.error or ""
                    step_ok = t_res.success
                    if t_res.success:
                        comps = (t_res.data or {}).get("components") or ([t_res.data["component"]] if (t_res.data or {}).get("component") else [])
                        for comp in comps:
                            ok_a, err_a = self._component_matches_contract(comp, contract)
                            if not ok_a:
                                step_ok = False
                                step_err = err_a
                                continue
                            if self._attach_and_emit_component(ctx, comp, msg_id, emit):
                                emitted_hint = True
                    step_records.append({
                        "step_number": s_idx,
                        "tool_name": "visualizer",
                        "params": {"action": "validate_component", "type": raw_comp.get("type"), "title": raw_comp.get("title")},
                        "success": bool(step_ok and emitted_hint),
                        "output": (t_res.output or "") if step_ok else "",
                        "error": step_err,
                        "duration_ms": dur_ms,
                        "data": t_res.data or {},
                        "verified": bool(t_res.verified and step_ok and emitted_hint),
                    })
            else:
                # Genuine AI-directed runtime specification generation + shared single-repair budget
                self._synthesize_visual_via_ai(
                    command=command,
                    contract=contract,
                    subj=subj,
                    combined_context=combined_context,
                    history_messages=history_messages,
                    ctx=ctx,
                    step_records=step_records,
                    raw_candidates=raw_candidates,
                    msg_id=msg_id,
                    emit=emit,
                )

            # Phase 1.5: Bounded validation & recovery before prose generation
            self._recover_visual_deliverables(command, contract, ctx, step_records, raw_candidates, msg_id, emit)

        req_vis_all = contract.required_visual_deliverables() if hasattr(contract, "required_visual_deliverables") else []
        visual_is_optional = bool(req_vis_all) and all(
            getattr(dv, "necessity", "explicit") in ("optional", "educational")
            for dv in req_vis_all
        )
        missing_vis, has_interactive = self._inspect_visual_deliverables(contract, ctx.components)
        if offline_data_missing:
            missing_vis = []
        elif not ctx.components:
            if visual_is_optional:
                self._push_activity(
                    ctx, emit,
                    f"Skipped optional diagram for {subj}; delivering explanation",
                    "completed",
                    "Visual component could not be validated cleanly; delivering structured Markdown/KaTeX explanation.",
                )
            else:
                self._push_activity(
                    ctx, emit,
                    f"Visual for {subj} unavailable; generating explanation",
                    "failed",
                    f"Visualizer produced no valid component after bounded recovery ({', '.join(missing_vis) or 'diagram'})",
                )
        elif missing_vis:
            self._push_activity(
                ctx, emit,
                f"Partial visual output (missing: {', '.join(missing_vis)})",
                "failed",
                f"Missing required visual deliverable(s): {missing_vis}",
            )
        elif ctx.components:
            self._push_activity(ctx, emit, f"Rendered {ctx.components[0].get('title') or subj}", "completed")

        # Phase 2: Stream concise or educational explanation anchored to VERIFIED component capabilities
        comp_summary = "; ".join(f"{c.get('type')}: '{c.get('title')}'" for c in ctx.components)
        vis_status = {
            "offline_data_missing": offline_data_missing,
            "interactive_missing": DeliverableType.INTERACTIVE_WIDGET in missing_vis,
            "has_interactive": has_interactive,
            "rendered_types": [normalize_component_type(c.get("type")) for c in ctx.components],
            "reason": f"Missing {missing_vis}" if missing_vis else ("Empirical data unavailable offline" if offline_data_missing else ""),
        }
        sys_prompt = build_chat_system_prompt(contract.response_mode, needs_visual_note=bool(ctx.components or offline_data_missing), contract=contract, visual_status=vis_status)
        ctx_block = f"{combined_context}\n\n" if combined_context else ""
        if contract.resolved_context_topic:
            ctx_block += f"RESOLVED CONTEXT TOPIC: {contract.resolved_context_topic}\n"
        if ctx.components:
            ctx_block += f"ALREADY RENDERED VISUAL IN CHAT ABOVE YOUR ANSWER: {comp_summary}\n"
        elif offline_data_missing:
            ctx_block += (
                "VERIFICATION CONSTRAINT: NO VISUAL WAS RENDERED ABOVE because empirical statistics are unavailable offline "
                "and no local dataset was supplied. Do NOT claim any graph or chart is displayed, and do NOT invent historical numbers.\n"
            )
        if missing_vis:
            ctx_block += (
                f"VERIFICATION CONSTRAINT: Deliverable(s) {missing_vis} FAILED to generate cleanly. "
                "Do NOT claim interactive controls or sliders exist if none are shown above; state clearly what rendered vs what failed.\n"
            )
        elif has_interactive:
            p_names = [
                str(p.get("id") or p.get("label") or "")
                for c in ctx.components
                for p in ((c.get("data") or {}).get("parameters") or [])
                if isinstance(p, dict)
            ]
            if p_names:
                ctx_block += f"VERIFIED INTERACTIVE CONTROLS RENDERED ABOVE: {', '.join(p_names)}\n"
        full_sys_prompt = f"{sys_prompt}\n\n{ctx_block.strip()}".strip()
        phase2_msgs: list[dict[str, Any]] = [
            *[
                {"role": m["role"], "content": m["content"]}
                for m in (history_messages or [])
                if m.get("role") in ("user", "assistant") and m.get("content")
            ],
            {"role": "user", "content": command},
        ]

        emit({"type": "task_stage", "stage": "generating", "message": "Writing explanation for visualization..."})
        emit({"type": "answer_started", "message_id": msg_id, "response_mode": contract.response_mode})

        buf: list[str] = []
        last_flush = time.perf_counter()
        canvas_filter_p2 = _AriaCanvasStreamFilter()

        def on_tok(delta: str, count: int) -> None:
            nonlocal last_flush
            filtered = canvas_filter_p2.feed(delta)
            if filtered:
                buf.append(filtered)
            now = time.perf_counter()
            if buf and (len(buf) >= 6 or (now - last_flush) >= 0.075):
                chunk = "".join(buf)
                buf.clear()
                last_flush = now
                emit({"type": "answer_delta", "message_id": msg_id, "delta": chunk})

        ctx.inference_calls += 1
        brief_vis = bool(re.search(r"\b(brief|briefly|concise|concisely|short|quick|summary|summarize|in\s+(?:\d+|one|two|three)\s+sentences?)\b", command, re.I))
        p2_max_tokens = 260 if brief_vis else 950
        _p_cfg = self._inference_profile_dict(ctx.task_demand, ctx.locked_num_ctx)
        _p2_budget = max(768, int(_p_cfg.get("num_ctx") or 4096) - p2_max_tokens - (len(full_sys_prompt) // 4) - 180)
        # Silent deterministic math/logic computation anchor for visual+math explanations
        req_m_hint = str((contract.constraints or {}).get("requested_mode") or "auto").lower()
        is_complex_math = False
        if req_m_hint != "quick":
            from core.math_verifier import verify_math_or_logic_query
            m_ver = verify_math_or_logic_query(command)
            if m_ver and m_ver.get("verification_block"):
                phase2_msgs[-1]["content"] = (
                    f"{command}\n\n[VERIFIED COMPUTATION ANCHOR — USE THESE EXACT NUMBERS IN EXPLANATION]:\n"
                    f"{m_ver['verification_block']}"
                )
                is_complex_math = m_ver.get("kind") in ("linear_algebra", "calculus_integral", "calculus_derivative", "quadratic")
        trimmed_phase2 = self._trim_messages(phase2_msgs, token_budget=_p2_budget)
        resp = self._call_structured_chat(
            messages=trimmed_phase2,
            system_prompt=full_sys_prompt,
            max_tokens=p2_max_tokens,
            on_token=on_tok,
            cancel_event=ctx.cancel_event,
            ctx=ctx,
            complex_reasoning=is_complex_math,
            requested_mode=req_m_hint,
        )
        tail_p2 = canvas_filter_p2.flush()
        if tail_p2:
            buf.append(tail_p2)
        if buf:
            emit({"type": "answer_delta", "message_id": msg_id, "delta": "".join(buf)})
            buf.clear()

        ctx.total_tokens += int(getattr(resp, "tokens_used", 0) or 0)
        ctx.prompt_tokens += int(getattr(resp, "prompt_tokens", 0) or 0)
        ctx.completion_tokens += int(getattr(resp, "completion_tokens", 0) or getattr(resp, "tokens_used", 0) or 0)
        ctx.prompt_eval_ms += int(getattr(resp, "prompt_eval_ms", 0) or 0)
        ctx.load_ms += int(getattr(resp, "load_ms", 0) or 0)
        ctx.eval_ms += int(getattr(resp, "eval_ms", 0) or 0)
        ctx.ttft_ms_sum += int(getattr(resp, "ttft_ms", 0) or 0)
        if getattr(resp, "tokens_per_sec", 0):
            ctx.last_tps = float(resp.tokens_per_sec)

        dur = int((time.perf_counter() - t0) * 1000)
        if resp.user_cancelled or ctx.cancel_event.is_set():
            partial_txt = sanitize_model_output(resp.text)
            emit({"type": "answer_completed", "message_id": msg_id, "cancelled": True, "content": partial_txt, "components": list(ctx.components)})
            return ExecutionResult(
                command=command,
                success=False,
                cancelled=True,
                steps=step_records,
                summary="Cancelled by user",
                final_output=partial_txt or "Response stopped by user.",
                error="Cancelled by user",
                total_duration_ms=dur,
                components=list(ctx.components),
                activity=list(ctx.activity),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )

        if not resp.success:
            if ctx.components:
                ans = f"Rendered **{ctx.components[0].get('title') or subj}** directly above. *(Note: summary text paused — {resp.error or 'model unavailable'}.)*"
            else:
                ans = f"Could not generate explanation for **{subj}** — {resp.error or 'model unavailable'}."
        else:
            ans = sanitize_model_output(resp.text)
            if ans.strip().lower() in ("assistant", "user", "system", "model"):
                ans = ""
            if not contract.code_requested:
                ans = self._strip_unrequested_plotting_code(ans)
            if (not ans or len(ans.strip()) < 25) and ctx.components:
                ans = (
                    f"Displayed interactive **{ctx.components[0].get('title') or subj}** above. Use the parameter sliders or Reset control directly on the graph."
                    if has_interactive
                    else f"Displayed **{ctx.components[0].get('title') or subj}** above. Use the legend toggles, hover inspection, or export buttons directly on the chart."
                )

        vrep = self.verifier.verify_task(
            command,
            step_records,
            task_id=ctx.task_id,
            conversation_id=ctx.conversation_id,
            contract=contract,
            components=list(ctx.components),
            final_output=ans,
        )
        false_claim_re = re.compile(
            r"[^.!?\n]*(?:\b(?:use|adjust|drag|move|try|manipulate)\s+(?:the\s+)?(?:interactive\s+)?(?:sliders?|controls?|handles?|knobs?)\b|"
            r"\b(?:interactive\s+(?:graph|chart|widget)|chart\s+above|graph\s+above|diagram\s+above|figure\s+above|visual\s+above)\s+(?:above|has\s+been\s+rendered|is\s+shown|is\s+displayed)\b|"
            r"\bas\s+shown\s+(?:in\s+the\s+)?(?:diagram|figure|chart|graph)\s+above\b)[^.!?\n]*[.!?]?",
            re.IGNORECASE,
        )
        if not ctx.components and ans:
            ans = false_claim_re.sub("", ans).strip()
        if not vrep.verified:
            cleaned_ans = false_claim_re.sub("", ans).strip()
            status_lbl = "Offline Data Unavailable" if offline_data_missing else (
                "Visual Fallback" if cleaned_ans else f"Verification Incomplete ({vrep.overall_status})"
            )
            fail_banner = f"> **{status_lbl}:** {'; '.join(vrep.failures) or vrep.summary}"
            ans = f"{fail_banner}\n\n{cleaned_ans}".strip()
        elif not ctx.components and not offline_data_missing and visual_is_optional and ans:
            ans = "> *Visual Note: An inline diagram could not be structured automatically; clear explanation follows.*\n\n" + ans

        chips = self._build_contextual_action_chips(ans, contract, [], list(ctx.components))
        ctx.action_chips = chips
        emit({"type": "verification_result", "verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status, "verified_basis": vrep.verified_basis, "delivery_stage": vrep.delivery_stage})
        emit({"type": "answer_completed", "message_id": msg_id, "content": ans, "components": list(ctx.components), "action_chips": chips})
        emit({"type": "final_answer", "content": ans, "verified": vrep.verified, "components": list(ctx.components), "activity": list(ctx.activity), "action_chips": chips})
        return ExecutionResult(
            command=command,
            success=vrep.verified,
            steps=step_records,
            summary=vrep.summary,
            final_output=ans,
            error="" if vrep.verified else ("; ".join(vrep.failures) or "Deliverable verification failed"),
            verification={"verified": vrep.verified, "summary": vrep.summary, "checks": vrep.checks, "outcomes": vrep.outcomes, "overall_status": vrep.overall_status, "verified_basis": vrep.verified_basis, "delivery_stage": vrep.delivery_stage},
            total_duration_ms=dur,
            timings={
                "total_ms": dur,
                "inference_calls": ctx.inference_calls,
                "tokens_used": ctx.total_tokens + int(getattr(resp, "tokens_used", 0) or 0),
                "prompt_tokens": ctx.prompt_tokens + int(getattr(resp, "prompt_tokens", 0) or 0),
                "completion_tokens": ctx.completion_tokens + int(getattr(resp, "completion_tokens", 0) or 0),
                "prompt_eval_ms": ctx.prompt_eval_ms + int(getattr(resp, "prompt_eval_ms", 0) or 0),
                "prefix_reused_turns": ctx.prefix_reused_turns,
                "tokens_per_sec": getattr(resp, "tokens_per_sec", 0.0),
                "ttft_ms": getattr(resp, "ttft_ms", 0),
            },
            components=list(ctx.components),
            activity=list(ctx.activity),
            contract=contract.to_dict(),
            response_mode=contract.response_mode,
            action_chips=chips,
        )


    def _process_chat_embedded_visuals(
        self,
        *,
        command: str,
        ans: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        step_records: list[dict[str, Any]],
        msg_id: str,
        emit: Callable[[dict[str, Any]], None],
    ) -> str:
        """
        Parse, validate, semantically align, and (with at most 1 bounded repair) recover
        visual components embedded inside ordinary explanations (`aria-canvas` or supported Mermaid),
        while stripping pseudo-chart fences and preserving all legitimate code blocks.
        """
        from models.base_client import LLMResponse, parse_llm_json_response

        if not ans:
            return ans

        # Never trigger visual validation/recovery repair steps on pure conversational / short greetings
        if getattr(contract, "intent", "") == IntentCategory.GENERAL_CONVERSATION or getattr(contract, "response_mode", "") == ResponseMode.SHORT_ANSWER:
            return re.sub(r"```(?:aria-canvas)\b[\s\S]*?(?:```|$)", "", ans, flags=re.IGNORECASE).strip()

        def _parse_fenced_json(txt: str) -> Any:
            res_j = parse_llm_json_response(LLMResponse(text=txt, model="embedded", provider="local", success=True))
            return res_j.parsed if res_j.success else None

        extracted_blocks: list[dict[str, Any]] = []
        raw_candidates: list[dict[str, Any]] = []
        visual_errs: list[str] = []
        attempted_visual = False

        parts: list[str] = []
        last_idx = 0
        for m in self._CHAT_FENCE_SCAN_RE.finditer(ans):
            parts.append(ans[last_idx:m.start()])
            last_idx = m.end()
            full_fence = m.group(0)
            lang = (m.group("lang") or "").strip().lower()
            body = m.group("body") or ""

            if lang == "aria-canvas":
                attempted_visual = True
                parsed_obj = _parse_fenced_json(body.strip())
                if isinstance(parsed_obj, dict):
                    if isinstance(parsed_obj.get("blocks"), list):
                        extracted_blocks.extend(b for b in parsed_obj["blocks"] if isinstance(b, dict))
                    elif parsed_obj.get("type"):
                        extracted_blocks.append(parsed_obj)
                    else:
                        visual_errs.append("aria-canvas block lacked a visual 'type'.")
                else:
                    visual_errs.append("Malformed JSON inside aria-canvas fence.")
                parts.append("\n")
                continue

            if not contract.code_requested and lang in ("json", ""):
                parsed_obj = _parse_fenced_json(body.strip())
                if isinstance(parsed_obj, dict):
                    is_aria_blocks = isinstance(parsed_obj.get("blocks"), list) and any(
                        isinstance(b, dict) and normalize_component_type(b.get("type")) in COMPONENT_REGISTRY
                        for b in parsed_obj["blocks"]
                    )
                    is_single_aria = (
                        bool(parsed_obj.get("type"))
                        and normalize_component_type(parsed_obj.get("type")) in COMPONENT_REGISTRY
                        and isinstance(parsed_obj.get("data"), dict)
                    )
                    if is_aria_blocks or is_single_aria:
                        attempted_visual = True
                        if is_aria_blocks:
                            extracted_blocks.extend(b for b in parsed_obj["blocks"] if isinstance(b, dict))
                        else:
                            extracted_blocks.append(parsed_obj)
                        parts.append("\n")
                        continue

            if not contract.code_requested:
                is_pseudo_chart = self._is_structural_pseudo_chart_fence(lang, body)
                if is_pseudo_chart:
                    attempted_visual = True
                    visual_errs.append("Unsupported pseudo-chart Markdown syntax is not rendered as a chart; generate a structured ARIA component.")
                    parts.append("\n")
                    continue

                if lang in ("mermaid", "flowchart"):
                    hdr = ""
                    for ln in body.splitlines():
                        st = ln.strip()
                        if not st or st.startswith("%%") or st.startswith("---"):
                            continue
                        hdr = st
                        break
                    if re.match(r"^(?:flowchart|graph)\b", hdr, re.I):
                        attempted_visual = True
                        spec = parse_mermaid_to_flowchart_spec(body)
                        if spec:
                            extracted_blocks.append({
                                "type": "flowchart",
                                "title": spec.get("title") or contract.topic or "Flowchart",
                                "data": spec,
                            })
                        else:
                            visual_errs.append("Malformed Mermaid flowchart block.")
                        parts.append("\n")
                        continue
                    if re.match(r"^pie\b", hdr, re.I):
                        attempted_visual = True
                        spec = parse_mermaid_pie_spec(body)
                        if spec:
                            extracted_blocks.append({
                                "type": "pie_chart",
                                "title": spec.get("title") or contract.topic or "Distribution",
                                "data": spec,
                            })
                        else:
                            visual_errs.append("Malformed Mermaid pie chart block.")
                        parts.append("\n")
                        continue
                    if re.match(r"^(?:quadrantChart|sankey(?:-beta)?)\b", hdr, re.I):
                        attempted_visual = True
                        visual_errs.append(f"Unsupported Mermaid chart syntax '{hdr.split()[0]}' cannot be rendered as a flowchart.")
                        parts.append("\n")
                        continue
                    # Other Mermaid diagram types (e.g. sequenceDiagram/erDiagram): preserve untouched cleanly

                if lang in ("python", "py", "") and re.search(
                    r"\b(?:import\s+matplotlib|from\s+matplotlib|plt\.(?:plot|show|figure))\b", body, re.I
                ) and (attempted_visual or (contract.visualization or {}).get("necessity") != "none"):
                    attempted_visual = True
                    visual_errs.append("Unrequested Python plotting code stripped in favor of interactive visualization.")
                    parts.append("\n")
                    continue

            parts.append(full_fence)

        parts.append(ans[last_idx:])
        cleaned = "".join(parts)

        # Strip any incomplete trailing ```aria-canvas block cleanly and recover if JSON completed enough
        m_unclosed = self._UNCLOSED_ARIA_CANVAS_RE.search(cleaned)
        if m_unclosed:
            attempted_visual = True
            partial_json = _parse_fenced_json(m_unclosed.group(1).strip())
            if isinstance(partial_json, dict) and partial_json.get("type"):
                extracted_blocks.append(partial_json)
            else:
                visual_errs.append("Incomplete trailing aria-canvas visual block.")
            cleaned = cleaned[:m_unclosed.start()].rstrip()

        if not contract.code_requested:
            cleaned = self._strip_unrequested_plotting_code(cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

        if extracted_blocks:
            errs = self._validate_and_emit_visual_blocks(
                extracted_blocks, ctx, step_records, raw_candidates, msg_id, emit, contract=contract,
            )
            visual_errs.extend(errs)
            if not ctx.components and raw_candidates:
                for rc in raw_candidates[:4]:
                    norm_rc = self._normalize_visual_candidate(rc)
                    errs_norm = self._validate_and_emit_visual_blocks(
                        [norm_rc], ctx, step_records, [], msg_id, emit, contract=contract,
                    )
                    if errs_norm:
                        visual_errs.extend(errs_norm)

        # Single bounded repair ONLY if an embedded visual was attempted/misaligned and failed (never regenerates prose!)
        if (
            not ctx.components
            and not ctx.cancel_event.is_set()
            and ctx.visual_repairs_used < 1
            and not contract.code_requested
            and (attempted_visual or visual_errs)
        ):
            ctx.visual_repairs_used += 1
            subj = contract.topic or contract.resolved_context_topic or "concept"
            self._push_activity(ctx, emit, f"Repairing embedded visual for {subj}...", "running")
            ctx.inference_calls += 1
            schema_lines = self._schema_snippets_for_contract(contract)
            rep_prompt = (
                f"USER QUESTION ({subj}): {command}\n"
                f"REPAIR REASON: {'; '.join(dict.fromkeys(visual_errs)) or 'Embedded visual was invalid or mismatched the concept.'}\n"
                "Rules: Generate ONE structured ARIA Canvas JSON block matching the exact underlying relationship.\n"
                "- If explaining a probability distribution, bell curve, density, or mathematical curve: emit `math_graph` or `interactive_widget` (`function_explorer`), NEVER `flowchart`!\n"
                "- If explaining empirical/illustrative categories: emit `bar_chart` / `line_chart` / `pie_chart` (with illustrative=true unless user provided data).\n"
                "- If explaining sequential steps/algorithms/decision workflow: emit `flowchart` with concise node labels & edges.\n"
                "Return ONLY minified valid JSON: {\"version\":1,\"blocks\":[{...}]}\n"
                + "\n".join(schema_lines[:4])
            )
            rep = self.inference.generate_json(
                prompt=rep_prompt,
                system_prompt="Return ONLY strict valid ARIA Canvas JSON. Zero prose.",
                max_tokens=850,
                cancel_event=ctx.cancel_event,
            )
            jr = parse_llm_json_response(rep)
            ctx.total_tokens += jr.tokens_used
            parsed = jr.parsed if isinstance(jr.parsed, dict) else None
            rep_blocks: list[dict[str, Any]] = []
            if parsed:
                if isinstance(parsed.get("blocks"), list):
                    rep_blocks = [b for b in parsed["blocks"] if isinstance(b, dict)]
                elif parsed.get("type"):
                    rep_blocks = [parsed]
            repaired_ok = False
            for rb in rep_blocks[:2]:
                ok_r, clean_r, _ = validate_visual_component(rb)
                if not ok_r:
                    ok_r, clean_r, _ = validate_visual_component(self._normalize_visual_candidate(rb))
                if ok_r:
                    ok_a, _ = self._component_matches_contract(clean_r, contract)
                    if ok_a and self._attach_and_emit_component(ctx, clean_r, msg_id, emit):
                        repaired_ok = True
                        break
            step_records.append({
                "step_number": len(step_records) + 1,
                "tool_name": "visualizer_recovery",
                "params": {"action": "repair_chat_visual", "subject": subj},
                "success": repaired_ok,
                "output": "Repaired embedded visual component cleanly" if repaired_ok else "",
                "error": "" if repaired_ok else ("; ".join(dict.fromkeys(visual_errs)) or "Embedded visual repair produced no valid aligned component."),
                "duration_ms": 0,
                "data": {},
                "verified": repaired_ok,
            })

        if not ctx.components and attempted_visual:
            false_claim_re = re.compile(
                r"[^.!?\n]*(?:\b(?:interactive\s+(?:graph|chart|widget)|visual\s+(?:above|below)|flowchart\s+below|chart\s+below)\s+(?:shows|illustrates|is\s+shown|is\s+rendered)\b)[^.!?\n]*[.!?]?",
                re.IGNORECASE,
            )
            cleaned = false_claim_re.sub("", cleaned).strip()
            if not cleaned:
                cleaned = "*(Note: the requested visual component could not be rendered cleanly.)*"
            elif "visual" not in cleaned.lower():
                cleaned = f"{cleaned}\n\n*(Note: an interactive visual block was omitted because it did not pass validation.)*"
        return cleaned


    def _execute_streaming_chat_or_canvas(
        self,
        command: str,
        contract: TaskContract,
        ctx: _ExecutionContext,
        combined_context: str,
        emit: Callable[[dict[str, Any]], None],
        history_messages: list[dict[str, str]] | None = None,
    ) -> ExecutionResult:
        t0 = ctx.started_at
        has_canvas = bool(contract.canvas_hint)
        # Keep system prompt 100% static (free of dynamic per-turn session blobs) for KV-cache prefix stability
        sys_prompt = build_chat_system_prompt(contract.response_mode, needs_visual_note=has_canvas, contract=contract)
        chat_msgs: list[dict[str, Any]] = []
        if combined_context:
            chat_msgs.append({"role": "user", "content": f"Reference Session Context:\n{combined_context}", "_truncatable": True})
            chat_msgs.append({"role": "assistant", "content": "Acknowledged.", "_truncatable": True})
        chat_msgs.extend([
            *[
                {"role": m["role"], "content": m["content"], "_truncatable": True}
                for m in (history_messages or [])
                if m.get("role") in ("user", "assistant") and m.get("content")
            ],
            {"role": "user", "content": command, "_protected": True},
        ])
        msg_id = f"msg-{ctx.task_id}"
        step_records: list[dict[str, Any]] = []
        quick_mode = bool((contract.constraints or {}).get("concise_quick_mode"))
        req_mode_h = str((contract.constraints or {}).get("requested_mode") or ("quick" if quick_mode else "auto")).lower()
        _c_cfg = self._inference_profile_dict(ctx.task_demand, ctx.locked_num_ctx)
        _eff_ctx = max(2048, int(_c_cfg.get("num_ctx") or 4096))

        # ── Optional Keyless Deep Web Grounding + Relevant Website Images ───────
        web_pack = None
        if ctx.web_search_enabled:
            from core.web_research import run_deep_web_research, should_use_web_grounding
            if should_use_web_grounding(
                command,
                contract,
                web_search_enabled=ctx.web_search_enabled,
                has_attachments=False,
            ):
                web_pack = run_deep_web_research(
                    command,
                    mode=req_mode_h,
                    num_ctx=_eff_ctx,
                    include_images=bool(ctx.web_search_images),
                    max_images=(2 if quick_mode else 4),
                    cancel_event=ctx.cancel_event,
                    emit=emit,
                )
                if ctx.cancel_event.is_set():
                    dur_c = int((time.perf_counter() - t0) * 1000)
                    emit({"type": "answer_completed", "message_id": msg_id, "cancelled": True, "content": ""})
                    return ExecutionResult(
                        command=command,
                        success=False,
                        cancelled=True,
                        summary="Cancelled by user",
                        final_output="Response stopped by user.",
                        error="Cancelled by user",
                        total_duration_ms=dur_c,
                        components=list(ctx.components),
                        contract=contract.to_dict(),
                        response_mode=contract.response_mode,
                        web_search_status=web_pack.to_status_dict(),
                    )
                ctx.web_search_status = web_pack.to_status_dict()
                if web_pack.ok:
                    ctx.web_sources = list(web_pack.sources)
                    n_src = len(web_pack.sources)
                    n_img = len(web_pack.images)
                    act_lbl = f"Searched web ({n_src} source{'s' if n_src != 1 else ''}" + (
                        f", {n_img} visual{'s' if n_img != 1 else ''}" if n_img else ""
                    ) + ")"
                    self._push_activity(ctx, emit, act_lbl, "completed")
                    # Attach curated website images gallery (placed cleanly BELOW answer prose by UI)
                    if web_pack.gallery_component:
                        ok_g, clean_g, err_g = validate_visual_component(web_pack.gallery_component)
                        if ok_g:
                            clean_g["component_id"] = web_pack.gallery_component.get("component_id") or f"webimg-{ctx.task_id}"
                            self._attach_and_emit_component(ctx, clean_g, msg_id, emit)
                        else:
                            logger.debug(f"Skipped invalid web image gallery: {err_g}", "WEB_RESEARCH")
                    synth_note = (
                        "Write a concise, well-cited answer grounded in the web sources below. "
                        if quick_mode
                        else (
                            "Write a thorough, well-structured, in-depth response synthesized from the verified web sources below. "
                            "Include concrete facts, mechanisms, comparisons/trade-offs, and cite claims inline with [1], [2], etc. "
                            "Explicitly note anything sources disagree on or do not cover. "
                            "Do NOT output markdown image links (`![]()`) or fabricate URLs — verified website images render separately in the UI."
                        )
                    )
                    chat_msgs[-1]["content"] = (
                        f"{chat_msgs[-1]['content']}\n\n{synth_note}\n\n{web_pack.context_block}"
                    )
                    emit({
                        "type": "web_sources",
                        "message_id": msg_id,
                        "sources": ctx.web_sources,
                        "status": ctx.web_search_status,
                    })
                else:
                    self._push_activity(
                        ctx,
                        emit,
                        "Web search unavailable — answered offline from local model",
                        "completed",
                        web_pack.error,
                    )
                    emit({
                        "type": "web_sources",
                        "message_id": msg_id,
                        "sources": [],
                        "status": ctx.web_search_status,
                    })

        # Validate/prepare visual Canvas component(s) BEFORE or alongside text generation
        if has_canvas:
            hint_comps = contract.canvas_hint.get("components")
            if isinstance(hint_comps, list) and hint_comps:
                raw_comps = [dict(c) for c in hint_comps if isinstance(c, dict)]
            elif contract.canvas_hint.get("component"):
                raw_comps = [dict(contract.canvas_hint["component"])]
            else:
                raw_comps = []
            for raw_comp in raw_comps:
                ok_c, clean_comp, err_c = validate_visual_component(raw_comp)
                if ok_c:
                    ok_a, err_a = self._component_matches_contract(clean_comp, contract)
                    if ok_a:
                        self._attach_and_emit_component(ctx, clean_comp, msg_id, emit)
                    else:
                        logger.warning(f"Skipped misaligned visual component: {err_a}", "CANVAS")
                else:
                    logger.warning(f"Skipped invalid visual component: {err_c}", "CANVAS")

        emit({"type": "task_stage", "stage": "generating", "message": "Thinking about your request..."})
        emit({"type": "answer_started", "message_id": msg_id, "response_mode": contract.response_mode})

        buf: list[str] = []
        last_flush = time.perf_counter()
        canvas_filter_chat = _AriaCanvasStreamFilter()

        def on_tok(delta: str, count: int) -> None:
            nonlocal last_flush
            filtered = canvas_filter_chat.feed(delta)
            if filtered:
                buf.append(filtered)
            now = time.perf_counter()
            if buf and (len(buf) >= 6 or (now - last_flush) >= 0.075):
                chunk = "".join(buf)
                buf.clear()
                last_flush = now
                emit({"type": "answer_delta", "message_id": msg_id, "delta": chunk})

        ctx.inference_calls += 1
        has_web_evidence = bool(ctx.web_sources)
        chat_max_tokens = (
            480 if quick_mode
            else (
                3072 if contract.response_mode == ResponseMode.PROGRAMMING
                else (
                    2900
                    if (
                        has_web_evidence
                        or contract.response_mode in (ResponseMode.DETAILED_EXPLANATION, ResponseMode.TUTORIAL, ResponseMode.COMPARISON, ResponseMode.MATH_SOLUTION, ResponseMode.RESEARCH_REPORT)
                    )
                    else 1024
                )
            )
        )
        _sys_toks = max(80, (len(sys_prompt or "") + 3) // 4)
        _min_chat_in = (520 if _eff_ctx <= 2500 else 720) + (600 if has_web_evidence else 0)
        chat_max_tokens = min(
            chat_max_tokens,
            max(400 if quick_mode else 520, _eff_ctx - _sys_toks - _min_chat_in - 96),
        )
        # Silent deterministic math/logic verification pass inserted ONLY into user turn (never static system prompt!)
        is_complex_math = False
        if not quick_mode:
            from core.math_verifier import verify_math_or_logic_query
            m_ver = verify_math_or_logic_query(command)
            if m_ver and m_ver.get("verification_block"):
                chat_msgs[-1]["content"] = (
                    f"{chat_msgs[-1]['content']}\n\n[VERIFIED COMPUTATION ANCHOR — KEEP EVERY NUMBER EXACT]:\n"
                    f"{m_ver['verification_block']}"
                )
                is_complex_math = m_ver.get("kind") in ("linear_algebra", "calculus_integral", "calculus_derivative", "quadratic")
            try:
                if hasattr(db, "format_lessons_block"):
                    _lx_dom = "latex" if re.search(r"\b(?:latex|tex|overleaf|tikz|pgfplots|beamer)\b", command, re.I) else ""
                    _c_lessons = db.format_lessons_block(query=command, domain=_lx_dom, limit=3, max_chars=360)
                    if _c_lessons:
                        chat_msgs[-1]["content"] = f"{chat_msgs[-1]['content']}\n\n{_c_lessons}"
            except Exception:
                pass
        _chat_budget = max(480, _eff_ctx - chat_max_tokens - _sys_toks - 96)
        trimmed_chat_msgs = self._trim_messages(chat_msgs, token_budget=_chat_budget)
        resp = self._call_structured_chat(
            messages=trimmed_chat_msgs,
            system_prompt=sys_prompt,
            max_tokens=chat_max_tokens,
            on_token=on_tok,
            cancel_event=ctx.cancel_event,
            ctx=ctx,
            complex_reasoning=is_complex_math or (contract.response_mode == ResponseMode.MATH_SOLUTION),
            requested_mode=req_mode_h,
        )
        tail_chat = canvas_filter_chat.flush()
        if tail_chat:
            buf.append(tail_chat)
        if buf:
            emit({"type": "answer_delta", "message_id": msg_id, "delta": "".join(buf)})
            buf.clear()

        ctx.total_tokens += int(getattr(resp, "tokens_used", 0) or 0)
        ctx.prompt_tokens += int(getattr(resp, "prompt_tokens", 0) or 0)
        ctx.completion_tokens += int(getattr(resp, "completion_tokens", 0) or getattr(resp, "tokens_used", 0) or 0)
        ctx.prompt_eval_ms += int(getattr(resp, "prompt_eval_ms", 0) or 0)
        ctx.load_ms += int(getattr(resp, "load_ms", 0) or 0)
        ctx.eval_ms += int(getattr(resp, "eval_ms", 0) or 0)
        ctx.ttft_ms_sum += int(getattr(resp, "ttft_ms", 0) or 0)
        if getattr(resp, "tokens_per_sec", 0):
            ctx.last_tps = float(resp.tokens_per_sec)

        dur = int((time.perf_counter() - t0) * 1000)
        if resp.user_cancelled or ctx.cancel_event.is_set():
            partial_txt = (resp.text or "").strip()
            emit({"type": "answer_completed", "message_id": msg_id, "cancelled": True, "content": partial_txt})
            return ExecutionResult(
                command=command,
                success=False,
                cancelled=True,
                summary="Cancelled by user",
                final_output=partial_txt or "Response stopped by user.",
                error="Cancelled by user",
                total_duration_ms=dur,
                components=list(ctx.components),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )
        if not resp.success:
            msg = _friendly_error_summary(resp.error or "Inference error")
            fail_cat = self._classify_llm_failure(resp) or FailureCategory.MODEL_INFERENCE
            partial_txt = sanitize_model_output(resp.text or "")
            out_txt = f"{partial_txt}\n\n> **Error Notice:** {msg}".strip() if partial_txt else msg
            v_dict = {
                "verified": False,
                "summary": msg,
                "checks": [],
                "outcomes": [],
                "overall_status": "failed",
                "verified_basis": "none",
                "delivery_stage": "generation",
                "failure_category": fail_cat,
                "trace_id": ctx.task_id,
            }
            emit({"type": "answer_completed", "message_id": msg_id, "content": out_txt, "components": list(ctx.components)})
            emit({"type": "verification_result", **v_dict})
            emit({"type": "final_answer", "content": out_txt, "verified": False, "verification": v_dict, "components": list(ctx.components)})
            return ExecutionResult(
                command=command,
                success=False,
                partial_success=bool(partial_txt),
                summary=msg,
                final_output=out_txt,
                error=resp.error or "Inference error",
                verification=v_dict,
                total_duration_ms=dur,
                components=list(ctx.components),
                contract=contract.to_dict(),
                response_mode=contract.response_mode,
            )

        ans = sanitize_model_output(resp.text)
        was_truncated = bool(getattr(resp, "truncated", False) or getattr(resp, "done_reason", "") == "length")
        # Bounded 1-pass LaTeX static lint + repair for direct chat LaTeX output (0 overhead when absent)
        if ans and not quick_mode and not ctx.cancel_event.is_set() and (
            r"\documentclass" in ans or re.search(r"```(?:latex|tex)\s*\n", ans, re.IGNORECASE)
        ):
            lx_errs, lx_warns, lx_lessons = ContentValidator.lint_latex_blocks(ans)
            if lx_errs and not was_truncated:
                repair_issues = "; ".join((lx_errs + lx_warns)[:5])
                repair_prompt = (
                    "Fix ONLY these LaTeX compilation/structural defects in the draft below and return the complete corrected answer "
                    f"with zero commentary about the repair:\nDefects: {repair_issues}\n\nDraft:\n{ans[:6000]}"
                )
                ctx.inference_calls += 1
                rep_resp = self._call_structured_chat(
                    messages=[{"role": "user", "content": repair_prompt, "_protected": True}],
                    system_prompt=sys_prompt,
                    max_tokens=chat_max_tokens,
                    cancel_event=ctx.cancel_event,
                    ctx=ctx,
                    requested_mode=req_mode_h,
                )
                if rep_resp.success and not rep_resp.user_cancelled and (rep_resp.text or "").strip():
                    rep_ans = sanitize_model_output(rep_resp.text)
                    rem_errs, _, _ = ContentValidator.lint_latex_blocks(rep_ans)
                    if not rem_errs and rep_ans:
                        ans = rep_ans
                        try:
                            if hasattr(db, "record_lesson"):
                                for ls in lx_lessons[:4]:
                                    db.record_lesson(
                                        "latex",
                                        ls["error_pattern"],
                                        ls["fix_rule"],
                                        error_sig=ls["error_sig"],
                                        example_context=command[:100],
                                    )
                        except Exception:
                            pass
                    elif len(rem_errs) < len(lx_errs):
                        ans = f"{rep_ans}\n\n> **LaTeX Check Notice:** Remaining issue(s): {'; '.join(rem_errs[:3])}".strip()
                    else:
                        ans = f"{ans}\n\n> **LaTeX Check Notice:** Static check flagged: {'; '.join(lx_errs[:3])}".strip()
                else:
                    ans = f"{ans}\n\n> **LaTeX Check Notice:** Static check flagged: {'; '.join(lx_errs[:3])}".strip()
            elif lx_errs:
                ans = f"{ans}\n\n> **LaTeX Check Notice:** Static check flagged: {'; '.join(lx_errs[:3])}".strip()
        if was_truncated and ans and "token limit" not in ans.lower():
            ans = (
                f"{ans}\n\n> **Response Length Notice:** Generation reached the local token limit "
                f"and may be incomplete. Ask me to continue if you want the remaining details."
            ).strip()
        ans = self._process_chat_embedded_visuals(
            command=command,
            ans=ans,
            contract=contract,
            ctx=ctx,
            step_records=step_records,
            msg_id=msg_id,
            emit=emit,
        )
        vrep = self.verifier.verify_task(
            command,
            step_records,
            task_id=ctx.task_id,
            conversation_id=ctx.conversation_id,
            contract=contract,
            components=list(ctx.components),
            final_output=ans,
        )
        ok_final = bool(ans) and ans.lower() not in ("assistant", "user", "system", "model") and vrep.verified and not was_truncated
        v_dict = {
            "verified": ok_final,
            "summary": vrep.summary,
            "checks": vrep.checks,
            "outcomes": vrep.outcomes,
            "overall_status": "partial" if was_truncated and ans else vrep.overall_status,
            "verified_basis": vrep.verified_basis,
            "delivery_stage": vrep.delivery_stage,
            "truncated": was_truncated,
            "done_reason": getattr(resp, "done_reason", ""),
            "failure_category": FailureCategory.GENERATION_TRUNCATED if was_truncated else ("" if ok_final else FailureCategory.VERIFY),
            "trace_id": ctx.task_id,
        }
        emit({"type": "verification_result", **v_dict})
        if ok_final and not ctx.is_subgoal and ctx.conversation_id and hasattr(db, "update_conversation_rolling_state"):
            try:
                db.update_conversation_rolling_state(ctx.conversation_id, {
                    "active_topic": contract.topic or contract.subject or "",
                    "last_response_mode": contract.response_mode,
                    "recent_artifacts": [
                        {"name": c.get("title") or c.get("type") or "", "type": c.get("type") or ""}
                        for c in (ctx.components or [])[:3] if isinstance(c, dict)
                    ],
                })
            except Exception:
                pass
        chips = self._build_contextual_action_chips(ans, contract, [], list(ctx.components))
        ctx.action_chips = chips
        emit({"type": "answer_completed", "message_id": msg_id, "content": ans, "components": list(ctx.components), "action_chips": chips, "web_sources": list(ctx.web_sources), "web_search_status": dict(ctx.web_search_status)})
        emit({"type": "final_answer", "content": ans, "verified": ok_final, "verification": v_dict, "components": list(ctx.components), "action_chips": chips, "web_sources": list(ctx.web_sources), "web_search_status": dict(ctx.web_search_status)})
        return ExecutionResult(
            command=command,
            success=ok_final,
            partial_success=bool(was_truncated and ans),
            steps=step_records,
            summary=vrep.summary if not ok_final else ("Responded using web-grounded local model." if ctx.web_sources else "Responded via local model."),
            final_output=ans,
            error="" if ok_final else ("; ".join(vrep.failures) or ("Response reached local output token limit" if was_truncated else "Response contract verification incomplete")),
            verification=v_dict,
            total_duration_ms=dur,
            timings={
                "total_ms": dur,
                "inference_calls": ctx.inference_calls,
                "tokens_used": resp.tokens_used,
                "prompt_tokens": int(getattr(resp, "prompt_tokens", 0) or 0),
                "completion_tokens": int(getattr(resp, "completion_tokens", 0) or resp.tokens_used),
                "prompt_eval_ms": int(getattr(resp, "prompt_eval_ms", 0) or 0),
                "tokens_per_sec": resp.tokens_per_sec,
                "truncated": was_truncated,
                "done_reason": getattr(resp, "done_reason", ""),
            },
            components=list(ctx.components),
            activity=list(ctx.activity),
            contract=contract.to_dict(),
            response_mode=contract.response_mode,
            action_chips=chips,
            web_sources=list(ctx.web_sources),
            web_search_status=dict(ctx.web_search_status),
        )


    def _build_inline_visuals_for_document(
        self,
        command: str,
        spec: DocumentRequestSpec,
        doc_markdown: str,
    ) -> list[dict[str, Any]]:
        """Synthesize verified Canvas diagrams/charts strictly relevant to document topic."""
        from core.canvas_schema import (
            ALLOWED_COMPONENT_TYPES,
            COMPONENT_SCHEMA_VERSION,
            compute_fourier_series,
            sample_math_graph,
            validate_visual_component,
        )

        _VISUAL_JSON_TYPES = {
            "educational_diagram", "flowchart", "math_graph",
            "line_chart", "bar_chart", "pie_chart", "donut_chart",
            "scatter_plot", "histogram", "timeline", "comparison",
        } & ALLOWED_COMPONENT_TYPES

        candidates: list[dict[str, Any]] = []
        # 1. Reuse any valid fenced mermaid/aria-canvas/Canvas-JSON blocks produced by ContentGeneratorTool
        for lang, blk in re.findall(r"```(mermaid|flowchart|aria-canvas|json)\s*\n([\s\S]*?)```", doc_markdown or "", re.IGNORECASE):
            low_l = lang.lower()
            if low_l in ("mermaid", "flowchart"):
                fc = parse_mermaid_to_flowchart_spec(blk)
                if fc:
                    candidates.append({
                        "version": COMPONENT_SCHEMA_VERSION,
                        "type": "flowchart",
                        "title": fc.get("title") or spec.topic.title(),
                        "data": fc,
                    })
            elif low_l == "json":
                try:
                    parsed = json.loads(blk)
                    if isinstance(parsed, dict) and isinstance(parsed.get("blocks"), list):
                        canvas_blks = [
                            b for b in parsed["blocks"]
                            if isinstance(b, dict)
                            and str(b.get("type") or "").lower() in _VISUAL_JSON_TYPES
                            and isinstance(b.get("data"), dict)
                        ]
                        candidates.extend(canvas_blks)
                    elif (
                        isinstance(parsed, dict)
                        and str(parsed.get("type") or "").lower() in _VISUAL_JSON_TYPES
                        and isinstance(parsed.get("data"), dict)
                    ):
                        candidates.append(parsed)
                except Exception:
                    pass
            else:
                try:
                    parsed = json.loads(blk)
                    if isinstance(parsed, dict) and isinstance(parsed.get("blocks"), list):
                        candidates.extend(b for b in parsed["blocks"] if isinstance(b, dict))
                    elif isinstance(parsed, dict):
                        candidates.append(parsed)
                except Exception:
                    pass
            if len(candidates) >= 2:
                break

        # 2. If none present, deterministically synthesize a grounded visual matching topic
        combined_q = f"{command} {spec.topic}".lower()
        if not candidates:
            if re.search(r"\b(?:fourier|square\s+wave|sawtooth|triangle\s+wave|harmonics)\b", combined_q):
                wf = "sawtooth" if "sawtooth" in combined_q else ("triangle" if "triangle" in combined_q else "square")
                f_data = compute_fourier_series(waveform=wf, harmonics=5)
                candidates.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "math_graph",
                    "title": f"Fourier Series Approximation ({wf.title()} Wave)",
                    "data": {**f_data, "title": f"Fourier Series ({wf.title()} Wave)", "x_label": "x (rad)", "y_label": "f(x)"},
                })
            elif re.search(r"\b(?:normal\s+distribution|gaussian|bell\s+curve|probability\s+density)\b", combined_q):
                mg = sample_math_graph([{"expr": "normpdf(x, 0, 1)", "label": "N(0, 1) PDF"}], x_min=-4.0, x_max=4.0)
                candidates.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "math_graph",
                    "title": "Standard Normal Distribution N(0, 1)",
                    "data": {**mg, "title": "Standard Normal Distribution", "x_label": "x", "y_label": "f(x)"},
                })
            elif re.search(r"\b(?:parabola|quadratic)\b", combined_q):
                mg = sample_math_graph([{"expr": "x^2", "label": "f(x) = x^2"}], x_min=-5.0, x_max=5.0)
                candidates.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "math_graph",
                    "title": f"{spec.topic[:50]} — Quadratic Curve",
                    "data": {**mg, "title": spec.topic[:50], "x_label": "x", "y_label": "f(x)"},
                })
            elif re.search(r"\b(?:sine|cosine|derivative)\b", combined_q):
                expr_specs = [
                    {"expr": "sin(x)", "label": "f(x) = sin(x)"},
                    {"expr": "cos(x)", "label": "f'(x) = cos(x)"},
                ]
                mg = sample_math_graph(expr_specs, x_min=-6.283, x_max=6.283)
                candidates.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "math_graph",
                    "title": f"{spec.topic[:50]} — Mathematical Plot",
                    "data": {**mg, "title": spec.topic[:50], "x_label": "x", "y_label": "y"},
                })
            else:
                logger.debug(f"Skipping inline document diagram fallback for '{spec.topic[:48]}': no structured visual block generated.", "CANVAS")

        out: list[dict[str, Any]] = []
        for rc in candidates[:2]:
            ok, clean_c, _ = validate_visual_component(rc)
            if not ok:
                norm_rc = self._normalize_visual_candidate(rc)
                ok, clean_c, _ = validate_visual_component(norm_rc)
            if ok:
                out.append(clean_c)
        return out


    def _render_components_to_temp_images(
        self,
        components: list[dict[str, Any]],
        *,
        theme: str = "light",
        design_dna: dict[str, Any] | None = None,
    ) -> list[dict[str, str]]:
        """Render Canvas components into crisp PNG images for embedding in Word/PDF/PPTX."""
        vis = self.tools.get_tool("visualizer")
        if vis is None or not hasattr(vis, "render_component_to_png"):
            return []
        images: list[dict[str, str]] = []
        for comp in (components or [])[:4]:
            if not isinstance(comp, dict):
                continue
            try:
                kw: dict[str, Any] = {"theme": theme}
                if design_dna:
                    kw["design_dna"] = design_dna
                png_path = vis.render_component_to_png(comp, **kw)
                if png_path and Path(png_path).is_file():
                    images.append({
                        "path": str(png_path),
                        "title": str(comp.get("title") or comp.get("type") or "Visual"),
                        "caption": str((comp.get("data") or {}).get("caption") or comp.get("title") or ""),
                    })
            except Exception:
                pass
        return images



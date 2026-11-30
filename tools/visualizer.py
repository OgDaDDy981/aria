"""
ARIA — First-Class Visualization Tool (v6.1)
Exposes structured plotting, Fourier series synthesis, data charting, educational SVG
diagrams, flowcharts, and interactive deterministic widgets directly to ARIA's
agent/execution pipeline as validated ToolResult outputs.
"""

from __future__ import annotations

from typing import Any

from core.canvas_schema import (
    ALLOWED_DIAGRAM_KINDS,
    ALLOWED_WIDGET_TEMPLATES,
    COMPONENT_SCHEMA_VERSION,
    compute_fourier_series,
    validate_response_blocks,
    validate_visual_component,
)
from tools.registry import ToolResult


class VisualizationTool:
    DESCRIPTION = (
        "Generate and render verified interactive graphs, Fourier approximations, data charts, "
        "educational diagrams, flowcharts, comparisons, metric summaries, timelines, interactive widgets, "
        "quizzes, and flashcards inline in the conversation. Always use this instead of writing Python plotting scripts."
    )
    CAPABILITIES = [
        "plot_function",
        "plot_signal",
        "plot_fourier",
        "create_chart",
        "create_educational_diagram",
        "create_flowchart",
        "create_interactive_widget",
        "create_comparison",
        "create_metrics",
        "create_quiz",
        "create_flashcards",
        "create_timeline",
        "create_image_gallery",
        "render_blocks",
        "validate_component",
    ]
    SIDE_EFFECTS = "ui_canvas_component_only"
    VERIFICATION_CAPABILITIES = ["canvas_schema_validation", "deterministic_data_computation"]
    SAFE_TO_RETRY = True

    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["action"],
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "plot_function",
                    "plot_signal",
                    "plot_fourier",
                    "create_chart",
                    "create_educational_diagram",
                    "create_flowchart",
                    "create_interactive_widget",
                    "create_comparison",
                    "create_metrics",
                    "create_quiz",
                    "create_flashcards",
                    "create_timeline",
                    "create_image_gallery",
                    "render_blocks",
                    "validate_component",
                ],
                "description": "Type of visual or adaptive UI component to synthesize.",
            },
            "title": {"type": "string", "description": "Descriptive component title."},
            "expressions": {
                "type": "array",
                "description": "Mathematical formulas in variable x, e.g. [{'expr':'sin(x)','label':'sin(x)'}].",
                "items": {"type": "object"},
            },
            "expr": {"type": "string", "description": "Single mathematical expression shorthand, e.g. 'x^2 - 2*x'."},
            "waveform": {
                "type": "string",
                "enum": ["square", "sawtooth", "triangle", "pulse"],
                "description": "Periodic waveform for plot_fourier (default square).",
            },
            "harmonics": {"type": "integer", "description": "Number of Fourier harmonics N (1..15, default 5)."},
            "x_min": {"type": "number", "description": "Lower domain bound (default -6.283185)."},
            "x_max": {"type": "number", "description": "Upper domain bound (default 6.283185)."},
            "discrete": {"type": "boolean", "description": "Plot discrete stem sequence x[n]."},
            "x_label": {"type": "string"},
            "y_label": {"type": "string"},
            "chart_type": {
                "type": "string",
                "enum": ["bar_chart", "line_chart", "pie_chart", "donut_chart", "scatter_plot", "histogram"],
            },
            "labels": {"type": "array", "items": {"type": "string"}},
            "values": {"type": "array"},
            "series": {"type": "array", "items": {"type": "object"}},
            "diagram_kind": {"type": "string", "description": "Diagram type: array, bst, avl_tree, linked_list, stack, queue, graph, block_diagram, hash_table, memory_hierarchy, pipeline, cpu_datapath, convolution, etc."},
            "highlighted_indices": {"type": "array", "items": {"type": "integer"}},
            "items": {"type": "array"},
            "levels": {"type": "array"},
            "nodes": {"type": "array"},
            "edges": {"type": "array"},
            "direction": {"type": "string", "enum": ["TD", "LR"]},
            "mermaid": {"type": "string"},
                    "widget_template": {"type": "string", "description": "Trusted widget template: function_explorer (generalized interactive parameterized math/scientific explorer), fourier_explorer, wave_explorer, exponential_explorer, normal_explorer, compound_interest, unit_converter, percentage_calculator, statistics_calculator, probability_calculator, binary_search_demo, sorting_demo, stack_queue_demo, tree_traversal_demo."},
                    "widget_type": {"type": "string", "description": "Alias for widget_template (prefer function_explorer for equations/functions)."},
                    "expression": {"type": "string", "description": "Parameterized RHS mathematical/scientific formula matching declared variable, parameters, and constants."},
                    "expressions": {"type": "array", "description": "Optional multiple curve series [{expr, label}] for function_explorer or math_graph.", "items": {"type": "object"}},
                    "variable": {"type": "string", "description": "Independent variable symbol (e.g. 'x', 't', 'T', 'V', 'n'; default 'x')."},
                    "domain": {"type": "object", "description": "Domain bounds {'min': number, 'max': number} for function_explorer."},
                    "x_label": {"type": "string", "description": "X-axis label."},
                    "y_label": {"type": "string", "description": "Y-axis label."},
                    "x_unit": {"type": "string", "description": "Optional independent variable unit (e.g. 'K', 's', 'L')."},
                    "y_unit": {"type": "string", "description": "Optional dependent quantity unit (e.g. 'kPa', 'm', 'mol')."},
                    "constants": {"type": "object", "description": "Named fixed constants dict (e.g. {'R': {'value': 8.314, 'unit': 'J/(mol*K)'}})."},
                    "parameters": {"type": "array", "description": "Interactive slider parameters [{id, label, default, min, max, step, unit}] for function_explorer.", "items": {"type": "object"}},
                    "derived_values": {"type": "array", "description": "Optional live computed quantities [{label, expr, unit, at}] displayed in telemetry.", "items": {"type": "object"}},
                    "selected_points": {"type": "array", "description": "Optional key reference coordinates [{label, x}] highlighted on the curve.", "items": {"type": "object"}},
                    "assumptions": {"type": "array", "description": "Optional physical/domain assumptions displayed concisely.", "items": {"type": "string"}},
                    "sample_count": {"type": "integer", "description": "Sample count (10..1000) for function_explorer."},
            "analysis": {"type": "string", "description": "Optional analytical summary mode ('quadratic' or 'general')."},
            "params": {"type": "object"},
            "metrics": {"type": "array", "description": "List of metric objects: [{label, value, unit, delta, percent, basis, note}]."},
            "questions": {"type": "array", "description": "List of quiz questions: [{question, type:'mcq|tf|short', options, correct_index, explanation}]."},
            "cards": {"type": "array", "description": "List of flashcards: [{front, back, hint, tag}]."},
            "steps": {"type": "array", "description": "List of timeline steps: [{title, detail, meta}]."},
            "images": {"type": "array", "description": "Local image references: [{path, caption}]."},
            "blocks": {"type": "array", "description": "Declarative block array combining charts, diagrams, comparisons, quizzes, etc."},
            "component": {"type": "object", "description": "Pre-built Canvas component payload for schema validation."},
            "include_interactive": {"type": "boolean", "description": "Also attach an interactive harmonic/wave explorer when appropriate."},
        },
    }

    def execute(self, params: dict[str, Any]) -> ToolResult:
        action = str(params.get("action") or "plot_function").strip().lower()
        title = str(params.get("title") or "").strip()

        try:
            raw_components: list[dict[str, Any]] = []

            if action == "plot_fourier":
                wf = str(params.get("waveform") or "square").strip().lower()
                n_harm = max(1, min(15, int(params.get("harmonics") or 7)))
                freq = float(params.get("frequency") or 1.0)
                amp = float(params.get("amplitude") or 1.0)
                x_min = float(params.get("x_min") if params.get("x_min") is not None else -6.283185)
                x_max = float(params.get("x_max") if params.get("x_max") is not None else 6.283185)
                fourier_data = compute_fourier_series(
                    waveform=wf,
                    harmonics=n_harm,
                    frequency=freq,
                    amplitude=amp,
                    x_min=x_min,
                    x_max=x_max,
                )
                if title:
                    fourier_data["title"] = title
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "math_graph",
                    "title": fourier_data["title"],
                    "data": fourier_data,
                })
                if bool(params.get("include_interactive", False)):
                    raw_components.append({
                        "version": COMPONENT_SCHEMA_VERSION,
                        "type": "interactive_demo",
                        "title": "Interactive Fourier Series Harmonic Explorer",
                        "data": {
                            "template": "fourier_explorer",
                            "params": {
                                "waveform": wf if wf in ("square", "sawtooth", "triangle", "pulse") else "square",
                                "harmonics": n_harm,
                                "frequency": freq,
                                "amplitude": amp,
                            },
                        },
                    })

            elif action == "validate_component":
                comp = params.get("component")
                if not isinstance(comp, dict):
                    return ToolResult(success=False, error="validate_component requires a 'component' dictionary.")
                raw_components.append(comp)

            elif action in ("plot_function", "plot_signal"):
                exprs_in = params.get("expressions")
                if not exprs_in and params.get("expr"):
                    exprs_in = [{"expr": str(params["expr"]), "label": str(params.get("label") or params["expr"])}]
                norm_exprs: list[dict[str, str]] = []
                if isinstance(exprs_in, list):
                    for it in exprs_in:
                        if isinstance(it, str):
                            norm_exprs.append({"expr": it, "label": it})
                        elif isinstance(it, dict) and it.get("expr"):
                            norm_exprs.append({
                                "expr": str(it["expr"]),
                                "label": str(it.get("label") or it["expr"]),
                            })
                if not norm_exprs:
                    return ToolResult(success=False, error="plot_function requires at least one valid mathematical expression.")

                x_min = float(params.get("x_min") if params.get("x_min") is not None else (-0 if params.get("discrete") else -6.283185))
                x_max = float(params.get("x_max") if params.get("x_max") is not None else (15 if params.get("discrete") else 6.283185))
                discrete = bool(params.get("discrete"))
                default_samples = max(2, min(200, int(round(x_max - x_min)) + 1)) if discrete else 360
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "math_graph",
                    "title": title or "Mathematical Plot",
                    "data": {
                        "title": title or "Mathematical Plot",
                        "variable": str(params.get("variable") or ("n" if discrete else "x")),
                        "expressions": norm_exprs,
                        "constants": params.get("constants") or {},
                        "x_min": x_min,
                        "x_max": x_max,
                        "samples": int(params.get("samples") or default_samples),
                        "discrete": discrete,
                        "x_label": str(params.get("x_label") or ("k" if discrete else "x")),
                        "y_label": str(params.get("y_label") or ("P(X = k)" if discrete else "y")),
                        "x_unit": str(params.get("x_unit") or ""),
                        "y_unit": str(params.get("y_unit") or ""),
                        "source_note": str(params.get("source_note") or ""),
                    },
                })

            elif action == "create_chart":
                ctype = str(params.get("chart_type") or "bar_chart").strip().lower()
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": ctype,
                    "title": title or "Data Chart",
                    "data": {
                        "title": title or "Data Chart",
                        "labels": params.get("labels") or [],
                        "values": params.get("values") or [],
                        "series": params.get("series") or [],
                        "x_label": str(params.get("x_label") or ""),
                        "y_label": str(params.get("y_label") or ""),
                        "unit": str(params.get("unit") or ""),
                        "illustrative": bool(params.get("illustrative", False)),
                        "center_label": str(params.get("center_label") or ""),
                        "source_note": str(params.get("source_note") or ""),
                    },
                })

            elif action == "create_educational_diagram":
                kind = str(params.get("diagram_kind") or params.get("kind") or "process").strip().lower()
                if kind not in ALLOWED_DIAGRAM_KINDS:
                    kind = "process"
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "educational_diagram",
                    "title": title or kind.replace("_", " ").title(),
                    "data": {
                        "kind": kind,
                        "title": title or kind.replace("_", " ").title(),
                        "caption": str(params.get("caption") or ""),
                        "items": params.get("items") or [],
                        "values": params.get("values") or [],
                        "levels": params.get("levels") or [],
                        "highlighted_indices": params.get("highlighted_indices") or [],
                        "nodes": params.get("nodes") or [],
                        "edges": params.get("edges") or [],
                    },
                })

            elif action == "create_flowchart":
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "flowchart",
                    "title": title or "Workflow Flowchart",
                    "data": {
                        "title": title or "Workflow Flowchart",
                        "direction": str(params.get("direction") or "TD"),
                        "nodes": params.get("nodes") or [],
                        "edges": params.get("edges") or [],
                        "groups": params.get("groups") or [],
                        "mermaid": params.get("mermaid") or "",
                    },
                })

            elif action == "create_interactive_widget":
                tpl = str(params.get("widget_template") or params.get("widget_type") or params.get("template") or "").strip().lower()
                if not tpl and (params.get("expression") or params.get("expressions") or params.get("parameters")):
                    tpl = "function_explorer"
                if tpl in ("graph_explorer", "interactive_math", "parabola_explorer", "math_explorer"):
                    tpl = "function_explorer"
                if tpl not in ALLOWED_WIDGET_TEMPLATES:
                    return ToolResult(success=False, error=f"Unsupported interactive widget template '{tpl}'.")
                if tpl == "function_explorer":
                    dom = params.get("domain") if isinstance(params.get("domain"), dict) else {}
                    if not dom and (params.get("x_min") is not None or params.get("x_max") is not None):
                        dom = {
                            "min": float(params.get("x_min") if params.get("x_min") is not None else -10.0),
                            "max": float(params.get("x_max") if params.get("x_max") is not None else 10.0),
                        }
                    raw_components.append({
                        "version": COMPONENT_SCHEMA_VERSION,
                        "type": "interactive_widget",
                        "title": title or "Interactive Mathematical Function Explorer",
                        "data": {
                            "widget_type": "function_explorer",
                            "template": "function_explorer",
                            "title": title or "Interactive Mathematical Function Explorer",
                            "variable": str(params.get("variable") or "x"),
                            "expression": str(params.get("expression") or params.get("expr") or ""),
                            "expressions": params.get("expressions") or [],
                            "domain": dom or {"min": -10.0, "max": 10.0},
                            "x_label": str(params.get("x_label") or params.get("variable") or "x"),
                            "y_label": str(params.get("y_label") or "y"),
                            "x_unit": str(params.get("x_unit") or ""),
                            "y_unit": str(params.get("y_unit") or ""),
                            "sample_count": int(params.get("sample_count") or params.get("samples") or 240),
                            "discrete": bool(params.get("discrete", False)),
                            "analysis": str(params.get("analysis") or ""),
                            "constants": params.get("constants") or {},
                            "parameters": params.get("parameters") or [],
                            "params": params.get("params") or {},
                            "derived_values": params.get("derived_values") or [],
                            "selected_points": params.get("selected_points") or [],
                            "assumptions": params.get("assumptions") or [],
                        },
                    })
                else:
                    comp_type = "interactive_demo" if ("demo" in tpl or "explorer" in tpl) else "interactive_calculator"
                    raw_components.append({
                        "version": COMPONENT_SCHEMA_VERSION,
                        "type": comp_type,
                        "title": title or tpl.replace("_", " ").title(),
                        "data": {
                            "widget_type": tpl,
                            "template": tpl,
                            "params": params.get("params") or {},
                        },
                    })
            elif action == "create_comparison":
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "comparison",
                    "title": title or "Side-by-Side Comparison",
                    "data": {
                        "title": title or "Side-by-Side Comparison",
                        "summary": str(params.get("summary") or params.get("caption") or ""),
                        "items": params.get("items") or [],
                        "rows": params.get("rows") or [],
                    },
                })
            elif action == "create_metrics":
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "metric_summary",
                    "title": title or "Key Metrics",
                    "data": {
                        "title": title or "Key Metrics",
                        "metrics": params.get("metrics") or params.get("items") or [],
                    },
                })
            elif action == "create_quiz":
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "quiz",
                    "title": title or "Interactive Knowledge Quiz",
                    "data": {
                        "title": title or "Interactive Knowledge Quiz",
                        "topic": str(params.get("topic") or title or ""),
                        "questions": params.get("questions") or [],
                    },
                })
            elif action == "create_flashcards":
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "flashcards",
                    "title": title or "Study Flashcards",
                    "data": {
                        "title": title or "Study Flashcards",
                        "cards": params.get("cards") or [],
                    },
                })
            elif action == "create_timeline":
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "timeline",
                    "title": title or "Step-by-Step Timeline",
                    "data": {
                        "title": title or "Step-by-Step Timeline",
                        "steps": params.get("steps") or params.get("items") or [],
                    },
                })
            elif action == "create_image_gallery":
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "image_gallery",
                    "title": title or "Local Visual Reference",
                    "data": {
                        "title": title or "Local Visual Reference",
                        "images": params.get("images") or [],
                    },
                })
            elif action == "render_blocks":
                ok_blk, valid_blk, errs_blk = validate_response_blocks({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "blocks": params.get("blocks") or [],
                })
                if not ok_blk:
                    return ToolResult(success=False, error="; ".join(errs_blk) or "No valid blocks provided.")
                raw_components.extend(valid_blk)
            else:
                return ToolResult(success=False, error=f"Unsupported visualizer action '{action}'.")

            validated: list[dict[str, Any]] = []
            for rc in raw_components:
                ok, clean_comp, err = validate_visual_component(rc)
                if not ok:
                    return ToolResult(success=False, error=f"Visual validation failed: {err}")
                validated.append(clean_comp)

            primary = validated[0]
            titles = ", ".join(c.get("title") or c.get("type") for c in validated)
            return ToolResult(
                success=True,
                output=f"Rendered {len(validated)} interactive visual component(s) in ARIA Canvas: {titles}. Do NOT output Python matplotlib scripts unless the user explicitly asks for code.",
                data={"component": primary, "components": validated},
                verified=True,
                verification_summary=f"Validated & prepared {len(validated)} Canvas component(s): {titles}",
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Visualization generation error: {e}")

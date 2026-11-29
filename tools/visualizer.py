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
    sample_math_graph,
    validate_visual_component,
)
from tools.registry import ToolResult


class VisualizationTool:
    DESCRIPTION = (
        "Generate and render verified interactive graphs, Fourier approximations, data charts, "
        "educational diagrams, flowcharts, and interactive widgets inline in the conversation. "
        "Always use this instead of writing Python plotting scripts when the user asks to plot, chart, graph, or illustrate visually."
    )
    CAPABILITIES = [
        "plot_function",
        "plot_signal",
        "plot_fourier",
        "create_chart",
        "create_educational_diagram",
        "create_flowchart",
        "create_interactive_widget",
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
                    "validate_component",
                ],
                "description": "Type of visual component to synthesize.",
            },
            "title": {"type": "string", "description": "Descriptive visualization title."},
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
                "enum": ["bar_chart", "line_chart", "pie_chart", "scatter_plot", "histogram"],
            },
            "labels": {"type": "array", "items": {"type": "string"}},
            "values": {"type": "array"},
            "series": {"type": "array", "items": {"type": "object"}},
            "diagram_kind": {"type": "string", "description": "Diagram type: bst, avl_tree, linked_list, stack, queue, hash_table, memory_hierarchy, pipeline, cpu_datapath, convolution, etc."},
            "items": {"type": "array"},
            "levels": {"type": "array"},
            "nodes": {"type": "array"},
            "edges": {"type": "array"},
            "direction": {"type": "string", "enum": ["TD", "LR"]},
            "mermaid": {"type": "string"},
            "widget_template": {"type": "string", "description": "Trusted widget template: fourier_explorer, wave_explorer, normal_explorer, exponential_explorer, compound_interest, binary_search_demo, sorting_demo, etc."},
            "params": {"type": "object"},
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

                x_min = float(params.get("x_min") if params.get("x_min") is not None else -6.283185)
                x_max = float(params.get("x_max") if params.get("x_max") is not None else 6.283185)
                discrete = bool(params.get("discrete") or action == "plot_signal" and params.get("discrete"))
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "math_graph",
                    "title": title or "Mathematical Plot",
                    "data": {
                        "title": title or "Mathematical Plot",
                        "expressions": norm_exprs,
                        "x_min": x_min,
                        "x_max": x_max,
                        "samples": int(params.get("samples") or 360),
                        "discrete": discrete,
                        "x_label": str(params.get("x_label") or ("n" if discrete else "x")),
                        "y_label": str(params.get("y_label") or ("x[n]" if discrete else "y")),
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
                        "mermaid": params.get("mermaid") or "",
                    },
                })

            elif action == "create_interactive_widget":
                tpl = str(params.get("widget_template") or params.get("template") or "").strip().lower()
                if tpl not in ALLOWED_WIDGET_TEMPLATES:
                    return ToolResult(success=False, error=f"Unsupported interactive widget template '{tpl}'.")
                raw_components.append({
                    "version": COMPONENT_SCHEMA_VERSION,
                    "type": "interactive_demo" if ("demo" in tpl or "explorer" in tpl) else "interactive_calculator",
                    "title": title or tpl.replace("_", " ").title(),
                    "data": {
                        "template": tpl,
                        "params": params.get("params") or {},
                    },
                })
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

"""Focused unit tests for generalized visualization taxonomy, contract precision, verification, Mermaid parsing, and chat visual pipeline."""

from __future__ import annotations

import threading
import unittest

from core.canvas_schema import (
    get_component_capabilities,
    get_component_visualization_families,
    parse_mermaid_pie_spec,
    parse_mermaid_to_flowchart_spec,
    validate_visual_component,
)
from core.contracts import DeliverableType, VisualizationFamily
from core.intent import build_task_contract, classify_deliverables, detect_canvas_request
from core.orchestrator import Orchestrator, _ExecutionContext
from safety.security import SecurityEngine
from core.verifier import VerificationEngine, verify_visual_contract_alignment
from models.base_client import LLMResponse
from tools.registry import ToolRegistry, ToolSpec
from tools.visualizer import VisualizationTool


class _FakeInfBudget:
    def __init__(self, json_replies=None, chat_replies=None):
        self.json_replies = list(json_replies or [])
        self.chat_replies = list(chat_replies or [])
        self.json_calls = []
        self.chat_calls = []

    def generate_json(self, prompt="", system_prompt="", max_tokens=800, cancel_event=None):
        self.json_calls.append({"prompt": prompt, "system_prompt": system_prompt})
        if self.json_replies:
            return self.json_replies.pop(0)
        return LLMResponse(text="{}", model="fake", provider="local", tokens_used=10, success=True)

    def stream_chat(self, messages=None, system_prompt="", max_tokens=800, on_token=None, cancel_event=None, **kwargs):
        self.chat_calls.append({"messages": messages, "system_prompt": system_prompt})
        if self.chat_replies:
            return self.chat_replies.pop(0)
        return LLMResponse(text="Ok", model="fake", provider="local", tokens_used=10, success=True)

    def chat(self, messages=None, system_prompt="", **kwargs):
        return self.stream_chat(messages=messages, system_prompt=system_prompt, **kwargs)

    def generate(self, prompt="", system_prompt="", **kwargs):
        return self.stream_chat(messages=[{"role": "user", "content": prompt}], system_prompt=system_prompt, **kwargs)


class TestVisualizationTaxonomyAndContract(unittest.TestCase):
    def test_equivalents_bar_graph_vs_math_graph_without_hardcoded_topics(self) -> None:
        c_bar = build_task_contract("Draw a bar graph comparing monthly coffee sales Q1=140, Q2=195, Q3=170, Q4=220")
        pv_bar = c_bar.primary_visual_deliverable()
        self.assertIsNotNone(pv_bar)
        self.assertEqual(pv_bar.type, DeliverableType.DATA_CHART)
        self.assertEqual(pv_bar.exact_component_type, "bar_chart")
        self.assertEqual(pv_bar.visualization_family, VisualizationFamily.CATEGORICAL_COMPARISON)
        self.assertEqual(pv_bar.source_provenance, "user_supplied")
        self.assertIsInstance(pv_bar.equation_or_dataset, dict)
        self.assertEqual(pv_bar.equation_or_dataset["labels"], ["Q1", "Q2", "Q3", "Q4"])
        self.assertEqual(pv_bar.equation_or_dataset["values"], [140.0, 195.0, 170.0, 220.0])

        # Inline supplied dataset must go straight to bar_chart, NOT constant y=140 math_graph
        hint = detect_canvas_request("Create a bar graph for Q1=140, Q2=195, Q3=170, Q4=220")
        self.assertIsNotNone(hint)
        self.assertEqual(hint["component"]["type"], "bar_chart")
        self.assertEqual(hint["component"]["data"]["series"][0]["values"], [140.0, 195.0, 170.0, 220.0])

    def test_other_chart_and_diagram_phrasings(self) -> None:
        c_scatter = build_task_contract("Plot a scatter graph of latency vs payload size")
        self.assertEqual(c_scatter.primary_visual_deliverable().exact_component_type, "scatter_plot")
        self.assertEqual(c_scatter.primary_visual_deliverable().visualization_family, VisualizationFamily.CORRELATION_SCATTER)

        c_hist = build_task_contract("Show a frequency distribution of exam scores")
        self.assertEqual(c_hist.primary_visual_deliverable().exact_component_type, "histogram")
        self.assertEqual(c_hist.primary_visual_deliverable().visualization_family, VisualizationFamily.FREQUENCY_DISTRIBUTION)

        c_flow = build_task_contract("Draw a process flow showing TLS handshake verification")
        self.assertEqual(c_flow.primary_visual_deliverable().exact_component_type, "flowchart")
        self.assertEqual(c_flow.primary_visual_deliverable().visualization_family, VisualizationFamily.PROCESS_FLOWCHART)

        c_offline = build_task_contract("Create a bar graph showing annual rainfall trends in Brazil from 2010 to 2024")
        pv_off = c_offline.primary_visual_deliverable()
        self.assertEqual(pv_off.exact_component_type, "bar_chart")
        self.assertEqual(pv_off.source_provenance, "unavailable_offline")

        # Interactive explorer preserves both deliverables
        c_inter = build_task_contract("Can you create an interactive graph for parabola?")
        req_types = {d.type for d in c_inter.deliverables if d.required}
        self.assertIn(DeliverableType.INTERACTIVE_WIDGET, req_types)
        self.assertIn(DeliverableType.MATHEMATICAL_GRAPH, req_types)


class TestStrictCapabilityAndVerification(unittest.TestCase):
    def test_math_graph_and_flowchart_cannot_substitute_cross_family(self) -> None:
        sine_comp = {
            "type": "math_graph",
            "title": "Sine Wave",
            "data": {"variable": "x", "expressions": [{"expr": "sin(x)", "label": "sin(x)"}], "x_min": -3, "x_max": 3},
        }
        ok_s, clean_sine, err_s = validate_visual_component(sine_comp)
        self.assertTrue(ok_s, err_s)
        self.assertNotIn(DeliverableType.DATA_CHART, get_component_capabilities(clean_sine))

        contract_bar = build_task_contract("Make a bar graph comparing A=10, B=25, C=15")
        ok_align, reason = verify_visual_contract_alignment(clean_sine, contract_bar.primary_visual_deliverable(), contract_bar)
        self.assertFalse(ok_align)
        self.assertIn("bar_chart", reason)

        # Flowchart must never satisfy probability distribution or density curve explanation
        flow_comp = {
            "type": "flowchart",
            "title": "Steps",
            "data": {"direction": "TD", "nodes": [{"id": "n1", "label": "Start"}, {"id": "n2", "label": "End"}], "edges": [{"from": "n1", "to": "n2"}]},
        }
        ok_f, clean_flow, err_f = validate_visual_component(flow_comp)
        self.assertTrue(ok_f, err_f)
        self.assertNotIn(DeliverableType.DIAGRAM, get_component_capabilities(clean_flow))

        contract_dist = build_task_contract("Explain the Weibull probability distribution curve")
        ok_df, reason_df = verify_visual_contract_alignment(clean_flow, None, contract_dist)
        self.assertFalse(ok_df)

        # Exact user-supplied data fidelity enforcement
        wrong_bar = {
            "type": "bar_chart",
            "title": "Wrong Numbers",
            "data": {"labels": ["A", "B", "C"], "series": [{"name": "Val", "values": [99, 88, 77]}]},
        }
        ok_wb, clean_wb, _ = validate_visual_component(wrong_bar)
        self.assertTrue(ok_wb)
        ok_fid, fid_reason = verify_visual_contract_alignment(clean_wb, contract_bar.primary_visual_deliverable(), contract_bar)
        self.assertFalse(ok_fid)

        # Offline unverified empirical data rejected when illustrative=False
        c_off = build_task_contract("Plot a bar graph of global lithium mining output in 2023")
        fake_bar = {"type": "bar_chart", "title": "Lithium Output", "data": {"labels": ["Australia", "Chile"], "series": [{"name": "kt", "values": [86, 44]}]}}
        ok_fb, clean_fb, _ = validate_visual_component(fake_bar)
        self.assertTrue(ok_fb)
        ok_off_a, off_reason = verify_visual_contract_alignment(clean_fb, c_off.primary_visual_deliverable(), c_off)
        self.assertFalse(ok_off_a)
        self.assertIn("offline", off_reason.lower())

        # Swapped category-to-value mapping MUST fail positional dataset check
        swapped_bar = {
            "type": "bar_chart",
            "title": "Swapped",
            "data": {"labels": ["A", "B", "C"], "series": [{"name": "Val", "values": [25, 10, 15]}]},
        }
        _, clean_swap, _ = validate_visual_component(swapped_bar)
        ok_sw, sw_reason = verify_visual_contract_alignment(clean_swap, contract_bar.primary_visual_deliverable(), contract_bar)
        self.assertFalse(ok_sw)
        self.assertIn("mismatch", sw_reason.lower())

        # Duplicate values must match multiplicities 1-to-1
        c_dup = build_task_contract("Create a bar chart: X=10, Y=10, Z=30")
        wrong_dup = {
            "type": "bar_chart",
            "title": "Wrong Dups",
            "data": {"labels": ["X", "Y", "Z"], "series": [{"name": "Val", "values": [10, 20, 30]}]},
        }
        _, clean_dup, _ = validate_visual_component(wrong_dup)
        self.assertFalse(verify_visual_contract_alignment(clean_dup, c_dup.primary_visual_deliverable(), c_dup)[0])

        # Expected unit must be present when specified
        c_unit = build_task_contract("Draw a bar graph: North=40%, South=60%")
        missing_unit_bar = {
            "type": "bar_chart",
            "title": "Regional Share",
            "data": {"labels": ["North", "South"], "series": [{"name": "Values", "values": [40, 60]}]},
        }
        _, clean_mu, _ = validate_visual_component(missing_unit_bar)
        ok_mu, mu_reason = verify_visual_contract_alignment(clean_mu, c_unit.primary_visual_deliverable(), c_unit)
        self.assertFalse(ok_mu)
        self.assertIn("%", mu_reason)

        # User-supplied mathematical formula numerical equivalence check
        c_eq = build_task_contract("Plot y = 2*x^2 - 3*x + 1 from -4 to 4")
        wrong_eq_plot = {
            "type": "math_graph",
            "title": "Wrong Parabola",
            "data": {"variable": "x", "x_min": -4, "x_max": 4, "expressions": [{"expr": "x^2 + 1", "label": "Wrong"}]},
        }
        _, clean_weq, _ = validate_visual_component(wrong_eq_plot)
        ok_weq, weq_reason = verify_visual_contract_alignment(clean_weq, c_eq.primary_visual_deliverable(), c_eq)
        self.assertFalse(ok_weq)
        self.assertIn("diverges", weq_reason.lower())

        right_eq_plot = {
            "type": "math_graph",
            "title": "Exact Parabola",
            "data": {"variable": "x", "x_min": -4, "x_max": 4, "expressions": [{"expr": "(2*x - 1)*(x - 1)", "label": "Factored form"}]},
        }
        _, clean_req, _ = validate_visual_component(right_eq_plot)
        self.assertTrue(verify_visual_contract_alignment(clean_req, c_eq.primary_visual_deliverable(), c_eq)[0])

        # Explicitly requested procedural flowchart for calculating probability distribution MUST pass
        c_prob_flow = build_task_contract("Create a flowchart explaining the procedure for calculating a probability distribution")
        self.assertEqual(c_prob_flow.primary_visual_deliverable().exact_component_type, "flowchart")
        flow_prob = {
            "type": "flowchart",
            "title": "Calculating a Probability Distribution",
            "data": {
                "direction": "TD",
                "nodes": [{"id": "n1", "label": "Compute Mean & Variance"}, {"id": "n2", "label": "Evaluate Probability Distribution"}],
                "edges": [{"from": "n1", "to": "n2"}],
            },
        }
        _, clean_fp, _ = validate_visual_component(flow_prob)
        self.assertTrue(verify_visual_contract_alignment(clean_fp, c_prob_flow.primary_visual_deliverable(), c_prob_flow)[0])

    def test_structural_pseudo_chart_x64_barchart_rejected_while_real_code_kept(self) -> None:
        self.assertTrue(Orchestrator._is_structural_pseudo_chart_fence("x64", "barChart\ntitle \"Metrics\"\nx-axis [A, B]\nvalues [10, 20]"))
        self.assertFalse(Orchestrator._is_structural_pseudo_chart_fence("c", "#include <stdio.h>\nint main() { int values[2] = {10, 20}; return 0; }"))
        cleaned = Orchestrator._strip_unrequested_plotting_code(
            "Summary:\n```x64\nbarChart\ntitle \"Outages\"\nx-axis [Auth, Billing]\nbar [14, 29]\n```\n```python\ndef add(a, b):\n    return a + b\n```"
        )
        self.assertNotIn("barChart", cleaned)
        self.assertIn("def add(a, b):", cleaned)


class TestMermaidStrictParsingAndOrchChatVisuals(unittest.TestCase):
    def test_mermaid_subgraph_br_chain_and_unsupported_rejection(self) -> None:
        xychart = """xychart-beta
title "Growth"
x-axis [2021, 2022]
bar [10, 20]"""
        self.assertIsNone(parse_mermaid_to_flowchart_spec(xychart))
        self.assertIsNone(parse_mermaid_to_flowchart_spec("sequenceDiagram\nAlice->>Bob: Hello"))

        mermaid_fc = """---
title: CI Check
---
flowchart TD
  direction LR
  subgraph BuildPhase [Build & Test]
    A[Clone Repo<br/>Checkout PR]:::primary --> B{Unit Tests<br/>Pass?}
  end
  B -->|Yes| C & D[Deploy Staging]
  B -- No --> E([Fix Failures]) --> A"""
        parsed = parse_mermaid_to_flowchart_spec(mermaid_fc)
        self.assertIsNotNone(parsed)
        node_ids = {n["id"]: n for n in parsed["nodes"]}
        self.assertNotIn("subgraph", "".join(node_ids).lower())
        self.assertNotIn("direction", "".join(node_ids).lower())
        self.assertIn("\n", node_ids["A"]["label"])
        self.assertFalse(any("primary" in n["label"] for n in parsed["nodes"]))
        self.assertEqual(len(parsed["groups"]), 1)
        self.assertEqual(parsed["groups"][0]["label"], "Build & Test")
        self.assertEqual(len(parsed["edges"]), 5)

        pie_spec = parse_mermaid_pie_spec('pie title Budget\n"R&D" : 45\n"Ops" : 55')
        self.assertIsNotNone(pie_spec)
        self.assertEqual(pie_spec["labels"], ["R&D", "Ops"])
        self.assertEqual(pie_spec["series"][0]["values"], [45.0, 55.0])

    def test_chat_embedded_visual_strips_pseudo_chart_preserves_code_and_uses_single_repair(self) -> None:
        reg = ToolRegistry()
        vis = VisualizationTool()
        reg.register("visualizer", vis)
        good_curve_json = (
            '{"version":1,"blocks":[{"type":"math_graph","title":"Exponential Decay Curve",'
            '"data":{"variable":"t","x_label":"Time (t)","y_label":"Quantity N(t)","x_min":0,"x_max":10,'
            '"expressions":[{"expr":"100 * exp(-0.3 * t)","label":"Decay"}]}}]}'
        )
        fake_inf = _FakeInfBudget(
            json_replies=[LLMResponse(text=good_curve_json, model="fake", provider="local", tokens_used=25, success=True)],
            chat_replies=[
                LLMResponse(
                    text=(
                        "Exponential decay halves a quantity every fixed interval.\n\n"
                        "```mermaid\nflowchart TD\nA[Start] --> B[Halve]\n```\n\n"
                        "```python\ndef decay(n0, k, t):\n    return n0 * (2.71828 ** (-k * t))\n```"
                    ),
                    model="fake", provider="local", tokens_used=40, success=True,
                )
            ],
        )
        orch = Orchestrator(tools=reg, inference_manager=fake_inf, security=SecurityEngine())
        contract = build_task_contract("Explain exponential probability distribution decay clearly")
        ctx = _ExecutionContext(task_id="t-chat-vis", conversation_id="c-1", cancel_event=threading.Event(), pause_event=threading.Event())
        events = []
        res = orch._execute_streaming_chat_or_canvas(
            command="Explain exponential probability distribution decay clearly",
            contract=contract,
            ctx=ctx,
            combined_context="",
            emit=events.append,
            history_messages=[],
        )
        # Misaligned flowchart rejected -> 1 bounded JSON repair produces math_graph, ordinary Python block preserved!
        self.assertEqual(len(fake_inf.json_calls), 1)
        self.assertEqual(ctx.visual_repairs_used, 1)
        self.assertEqual(len(res.components), 1)
        self.assertEqual(res.components[0]["type"], "math_graph")
        self.assertIn("def decay(", res.final_output)
        self.assertNotIn("flowchart TD", res.final_output)
        self.assertTrue(res.success, res.error)

    def test_offline_missing_data_skips_synthetic_fabrication(self) -> None:
        reg = ToolRegistry()
        vis = VisualizationTool()
        reg.register("visualizer", vis)
        fake_inf = _FakeInfBudget(
            chat_replies=[
                LLMResponse(
                    text="Empirical multi-year rainfall totals are not stored offline. Share your measurements or ask for an illustrative example.",
                    model="fake", provider="local", tokens_used=20, success=True,
                )
            ]
        )
        orch = Orchestrator(tools=reg, inference_manager=fake_inf, security=SecurityEngine())
        contract = build_task_contract("Create a bar graph of Brazil annual exports from 2018 to 2024")
        ctx = _ExecutionContext(task_id="t-off", conversation_id="c-off", cancel_event=threading.Event(), pause_event=threading.Event())
        res = orch._execute_visual_response_pipeline(
            command="Create a bar graph of Brazil annual exports from 2018 to 2024",
            contract=contract,
            ctx=ctx,
            combined_context="",
            emit=lambda _: None,
            history_messages=[],
        )
        # Zero fake charts synthesized or emitted!
        self.assertEqual(len(fake_inf.json_calls), 0)
        self.assertEqual(res.components, [])
        self.assertFalse(res.success)
        self.assertIn(res.verification["overall_status"], ("failed", "partially_completed"))
        self.assertIn("Offline Data Unavailable", res.final_output)


if __name__ == "__main__":
    unittest.main()

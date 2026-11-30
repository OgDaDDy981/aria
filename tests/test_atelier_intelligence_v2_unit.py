"""
Targeted Unit Verification Suite — ARIA Atelier Intelligence, Math, Documents & Verification Upgrades.
Covers:
  - Single TaskContract authority + ambiguous classifier preservation
  - Contextual anaphoric follow-up resolution ("graph representation of this distribution" -> Poisson)
  - No phantom PowerPoint (.pptx) requirement on "representation" or PDF-creation on attachment reading
  - Universal discrete vs continuous math primitives + PMF/PDF invariant verification
  - Shared document extraction (.pdf sections/questions, .xlsx sheets, unreadable scans) + CoverageManifest
  - Input source provenance vs output artifacts + capability-denial rejection + offline reference vs volatile data
"""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.canvas_schema import SafeMathExpression, sample_math_graph, validate_visual_component
from core.contracts import DeliverableSpec, DeliverableType, IntentCategory, VisualizationFamily
from core.document_intel import (
    build_grounded_document_context,
    evaluate_document_coverage,
    extract_document_structure,
)
from core.intent import build_task_contract, resolve_contextual_topic
from core.verifier import VerificationEngine, verify_visual_contract_alignment
from memory.database import db
from models.base_client import LLMResponse


def _build_minimal_two_page_pdf(out_path: Path) -> None:
    """Create a real valid 2-page text PDF using reportlab (already installed in workspace venv) or pypdf fallback."""
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(out_path), pagesize=letter)
    y = 750
    c.drawString(50, y, "Tutorial 11: Groups")
    y -= 24
    for i in range(1, 11):
        c.drawString(50, y, f"{i}. Show property {i} holds for group (G, *) of order n = {i + 2}.")
        y -= 20
    c.showPage()
    c.drawString(50, 750, "Tutorial 12: Subgroups and Morphisms")
    c.drawString(50, 725, "1. Prove the kernel of a group homomorphism is a normal subgroup.")
    c.drawString(50, 700, "2. State and apply Lagrange's theorem.")
    c.save()


def _build_blank_scan_pdf(out_path: Path) -> None:
    """Create a valid PDF page with zero text operators (simulating an image-only scan)."""
    import pypdf

    w = pypdf.PdfWriter()
    w.add_blank_page(width=400, height=500)
    with open(out_path, "wb") as fh:
        w.write(fh)


class TestContextAndContractIntegrity(unittest.TestCase):
    def test_poisson_representation_followup_preserves_topic_and_no_pptx(self):
        ctx = (
            "REFERENCED CONVERSATION ARTIFACTS:\n"
            "- [component] Earlier Wave Plot (math_graph)\n\n"
            "THREAD HISTORY:\n"
            "USER [Topic: Poisson distribution]: explain Poisson distribution\n"
            "ASSISTANT [Topic: Poisson distribution]: A discrete random variable X follows Poisson(lambda) with PMF P(X=k)=e^-lambda lambda^k / k!."
        )
        cmd = "I need a graph representation of this distribution."
        resolved = resolve_contextual_topic(cmd, ctx)
        self.assertEqual(resolved.lower(), "poisson distribution")

        contract = build_task_contract(cmd, context_text=ctx)
        self.assertEqual(contract.intent, IntentCategory.VISUALIZATION)
        self.assertEqual(contract.visualization.get("family"), VisualizationFamily.PROBABILITY_DISTRIBUTION)
        self.assertNotIn("office_suite", contract.allowed_tools)
        self.assertFalse(any(o.key == "file_verified" for o in contract.required_outcomes))

        # Verifier must NOT hallucinate a missing PowerPoint from "representation"
        vrep = VerificationEngine().verify_task(
            cmd,
            [{"step_number": 1, "tool_name": "visualizer", "success": True, "data": {}}],
            contract=contract,
            components=[{
                "version": 1,
                "type": "math_graph",
                "title": "Poisson Distribution PMF (λ = 4)",
                "data": {
                    "variable": "k",
                    "discrete": True,
                    "x_min": 0,
                    "x_max": 12,
                    "constants": {"lam": 4},
                    "expressions": [{"expr": "poisson_pmf(k, lam)", "label": "Poisson(λ=4)"}],
                },
            }],
            final_output="Here is the discrete stem plot of the Poisson PMF for lambda = 4.",
        )
        self.assertTrue(vrep.verified, msg=f"Unexpected failures: {vrep.failures}")
        self.assertFalse(any("PowerPoint" in f or ".pptx" in f for f in vrep.failures))

    def test_ambiguous_classifier_preserves_rich_deliverables(self):
        fake_inf = SimpleNamespace(
            generate_json=lambda **_: LLMResponse(
                text=json.dumps({
                    "intent": "visualization",
                    "response_mode": "chart_based_explanation",
                    "objective": "Show chart",
                    "deliverables": ["data_chart"],
                    "tools": ["visualizer"],
                }),
                success=True,
            )
        )
        contract = build_task_contract(
            "Organize my folder and also bar chart Apples 10, Bananas 20 (kg)",
            inference_manager=fake_inf,
        )
        self.assertFalse(any(o.key == "objective_done" for o in contract.required_outcomes))

    def test_attached_pdf_solve_request_routes_to_analysis_not_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_p = Path(tmp) / "dm26-tut1112.pdf"
            _build_minimal_two_page_pdf(pdf_p)
            cmd = (
                "Solve all questions from Tutorial 11, using the following format: "
                "Question -> Given -> Formula -> Complete step-by-step solution."
            )
            contract = build_task_contract(
                cmd,
                context_text="THREAD HISTORY:\nUSER: explain Poisson distribution",
                attachments=[{"name": "dm26-tut1112.pdf", "path": str(pdf_p)}],
            )
            self.assertNotEqual(contract.intent, IntentCategory.DOCUMENT_CREATION)
            self.assertNotIn("office_suite", contract.allowed_tools)
            self.assertIn("Question -> Given -> Formula", contract.formatting)
            outcome_keys = {o.key for o in contract.required_outcomes}
            self.assertIn("source_accessed", outcome_keys)
            self.assertIn("document_covered", outcome_keys)
            self.assertEqual(contract.resolved_context_topic, "")


class TestUniversalMathAndVerification(unittest.TestCase):
    def test_discrete_and_continuous_primitives(self):
        sampled = sample_math_graph(
            [{"expr": "poisson_pmf(k, lam)", "label": "Poisson(λ=4)"}],
            x_min=0,
            x_max=12,
            discrete=True,
            variable="k",
            constants={"lam": 4.0},
        )
        self.assertTrue(sampled["discrete"])
        pts = sampled["series"][0]["points"]
        self.assertEqual([pt["x"] for pt in pts], [float(i) for i in range(13)])
        p4 = pts[4]["y"]
        expected_p4 = math.exp(-4.0) * (4.0 ** 4) / math.factorial(4)
        self.assertAlmostEqual(p4, expected_p4, places=6)
        total = sum(pt["y"] for pt in pts if pt["y"] is not None)
        self.assertLessEqual(total, 1.0001)

        self.assertAlmostEqual(SafeMathExpression("binomial_pmf(k, 5, 0.4)", variable="k").eval_at(2), 0.3456, places=4)
        self.assertAlmostEqual(SafeMathExpression("normal_cdf(0, 0, 1)").eval_at(0), 0.5, places=6)

    def test_verifier_blocks_gaussian_substitution_for_discrete_poisson(self):
        ok, clean_norm, err_s = validate_visual_component({
            "type": "math_graph",
            "title": "Normal Distribution Bell Curve",
            "data": {
                "variable": "x",
                "discrete": False,
                "x_min": -4,
                "x_max": 4,
                "expressions": [{"expr": "normpdf(x, 0, 1)", "label": "Gaussian"}],
            },
        })
        self.assertTrue(ok, err_s)
        dv = DeliverableSpec(
            type=DeliverableType.MATHEMATICAL_GRAPH,
            visualization_family=VisualizationFamily.PROBABILITY_DISTRIBUTION,
            subject="Poisson distribution",
        )
        ctr = build_task_contract("I need a graph representation of this distribution", context_text="USER: explain Poisson distribution")
        aligned, reason = verify_visual_contract_alignment(clean_norm, dv, ctr)
        self.assertFalse(aligned)
        self.assertIn("discrete=True", reason)

        ok2, clean_pois, err_s2 = validate_visual_component({
            "type": "math_graph",
            "title": "Poisson Distribution PMF (λ = 3)",
            "data": {
                "variable": "k",
                "discrete": True,
                "x_min": 0,
                "x_max": 12,
                "constants": {"lam": 3},
                "expressions": [{"expr": "poisson_pmf(k, lam)", "label": "Poisson(λ=3)"}],
            },
        })
        self.assertTrue(ok2, err_s2)
        aligned_ok, reason_ok = verify_visual_contract_alignment(clean_pois, dv, ctr)
        self.assertTrue(aligned_ok, reason_ok)


class TestDocumentIntelligenceAndHonestVerification(unittest.TestCase):
    def test_pdf_section_extraction_and_coverage_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_p = Path(tmp) / "dm26-tut1112.pdf"
            _build_minimal_two_page_pdf(pdf_p)
            doc = extract_document_structure(pdf_p)
            self.assertTrue(doc["readable"])
            self.assertEqual(doc["page_count"], 2)
            self.assertEqual(len(doc["questions"]), 12)

            bundle = build_grounded_document_context(
                [{"name": "dm26-tut1112.pdf", "path": str(pdf_p)}],
                command="Solve all questions from Tutorial 11",
            )
            man = bundle["manifest"]
            self.assertEqual(len(man["expected_items"]), 10)
            self.assertEqual(len(set(man["expected_items"])), 10)
            self.assertEqual([man["short_labels"][iid] for iid in man["expected_items"]], [f"Q{i}" for i in range(1, 11)])
            self.assertIn("Tutorial 11: Groups", bundle["context_text"])

            partial_ans = "\n\n".join(
                f"### Question {i}\n**Given:** Order n={i+2}.\n**Solution:** Detailed step-by-step group proof for item {i}."
                for i in range(1, 4)
            )
            cov = evaluate_document_coverage(man, partial_ans)
            self.assertEqual(cov["status"], "partial")
            self.assertEqual(cov["covered_count"], 3)
            self.assertEqual([man["short_labels"][iid] for iid in cov["missing_items"]], [f"Q{i}" for i in range(4, 11)])

            # Empty/scanned PDF is handled honestly without inventing text
            scan_p = Path(tmp) / "scanned.pdf"
            _build_blank_scan_pdf(scan_p)
            scan_doc = extract_document_structure(scan_p)
            self.assertFalse(scan_doc["readable"])
            self.assertEqual(scan_doc["readability_status"], "unreadable_scan")

    def test_input_pdf_never_registered_as_output_and_refusal_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_p = Path(tmp) / "input_tut.pdf"
            _build_minimal_two_page_pdf(pdf_p)
            ctr = build_task_contract(
                "Solve all questions from Tutorial 11",
                attachments=[{"name": "input_tut.pdf", "path": str(pdf_p)}],
            )
            ctr.sources = [{"kind": "attached_file", "name": "input_tut.pdf", "path": str(pdf_p), "status": "extracted", "role": "input_source"}]
            ctr.coverage = {"expected_items": ["Q1", "Q2"], "covered_items": ["Q1"], "missing_items": ["Q2"], "status": "partial"}

            with patch.object(db, "register_artifact") as mock_reg:
                vrep = VerificationEngine().verify_task(
                    "Solve all questions from Tutorial 11",
                    [{
                        "step_number": 1,
                        "tool_name": "file_manager",
                        "params": {"operation": "read_pdf", "filename": str(pdf_p)},
                        "success": True,
                        "data": {"file_path": str(pdf_p), "source_role": "input_source", "operation": "read_pdf"},
                    }],
                    contract=ctr,
                    final_output="I don't have file-upload capability to read your PDF.",
                )
                mock_reg.assert_not_called()
            self.assertFalse(vrep.verified)
            self.assertIn(vrep.overall_status, ("failed", "partial"))

    def test_ordered_data_provenance_classification(self):
        c_ref = build_task_contract("Draw a population bar graph comparing the five largest economies in the world.")
        dv_ref = c_ref.primary_visual_deliverable()
        self.assertIsNotNone(dv_ref)
        self.assertEqual(dv_ref.source_provenance, "model_estimated_historical")

        c_live = build_task_contract("Plot a bar chart of today's Bitcoin price right now")
        dv_live = c_live.primary_visual_deliverable()
        self.assertIsNotNone(dv_live)
        self.assertEqual(dv_live.source_provenance, "unavailable_offline")


class TestStabilizationAndEfficiencyInvariants(unittest.TestCase):
    def test_intent_boundary_guards_chrome_word_code_showing(self):
        c_browser_q = build_task_contract("How does Chrome isolate processes per tab?")
        self.assertEqual(c_browser_q.allowed_tools, [])
        self.assertIn("browser_control", c_browser_q.forbidden_tools)
        self.assertFalse(c_browser_q.authorization_required)

        c_browser_cmp = build_task_contract("How does Chrome render Flexbox layouts vs CSS Grid?")
        self.assertNotIn("browser_control", c_browser_cmp.allowed_tools)
        self.assertFalse(c_browser_cmp.authorization_required)

        c_word_q = build_task_contract("Explain what styles exist inside Microsoft Word headings")
        self.assertEqual(c_word_q.allowed_tools, [])
        self.assertNotIn("office_suite", c_word_q.allowed_tools)

        c_code_show = build_task_contract("Show me Python code with unit test cases for binary search")
        self.assertEqual(c_code_show.allowed_tools, [])
        self.assertEqual(c_code_show.intent, IntentCategory.CODE_GENERATION)
        self.assertNotIn("code_runner", c_code_show.allowed_tools)

    def test_discrete_sequence_cdf_pdf_and_mixed_verification(self):
        c_binom_prose = build_task_contract("Plot binomial distribution PMF for n = 20 trials and p = 0.4 cleanly on an appropriate support domain")
        dv_bp = c_binom_prose.primary_visual_deliverable()
        self.assertIsNotNone(dv_bp)
        self.assertEqual(dv_bp.equation_or_dataset, "")

        c_seq = build_task_contract("Plot discrete sequence a(n) = n^2 for n = 1 to 6")
        dv_seq = c_seq.primary_visual_deliverable()
        self.assertIsNotNone(dv_seq)
        self.assertEqual(dv_seq.visualization_family, VisualizationFamily.DISCRETE_SEQUENCE)

        # Discrete CDF has values in [0, 1] and is nondecreasing; sum > 1 must be allowed
        ok_cdf, comp_cdf, err_cdf = validate_visual_component({
            "type": "math_graph",
            "title": "Poisson CDF (λ = 2)",
            "data": {
                "variable": "k",
                "discrete": True,
                "x_min": 0,
                "x_max": 6,
                "constants": {"lam": 2},
                "expressions": [{"expr": "poisson_cdf(k, lam)", "label": "Poisson CDF"}],
            },
        })
        self.assertTrue(ok_cdf, err_cdf)
        ctr_cdf = build_task_contract("Plot cumulative distribution function of Poisson with lambda = 2")
        aligned_cdf, reason_cdf = verify_visual_contract_alignment(comp_cdf, ctr_cdf.primary_visual_deliverable(), ctr_cdf)
        self.assertTrue(aligned_cdf, reason_cdf)

        # Continuous PDF (exponential lambda=2 -> f(0)=2 > 1.0) must be accepted
        ok_pdf, comp_pdf, err_pdf = validate_visual_component({
            "type": "math_graph",
            "title": "Exponential PDF (λ = 2)",
            "data": {
                "variable": "x",
                "discrete": False,
                "x_min": 0,
                "x_max": 3,
                "constants": {"lam": 2},
                "expressions": [{"expr": "exponential_pdf(x, lam)", "label": "Exp(λ=2)"}],
            },
        })
        self.assertTrue(ok_pdf, err_pdf)
        ctr_pdf = build_task_contract("Plot exponential PDF with lambda = 2")
        aligned_pdf, reason_pdf = verify_visual_contract_alignment(comp_pdf, ctr_pdf.primary_visual_deliverable(), ctr_pdf)
        self.assertTrue(aligned_pdf, reason_pdf)

        # Mixed discrete + continuous comparison allowed when both requested
        ok_mix, comp_mix, err_mix = validate_visual_component({
            "type": "math_graph",
            "title": "Poisson PMF vs Normal Approximation",
            "data": {
                "variable": "x",
                "x_min": 0,
                "x_max": 12,
                "constants": {"lam": 5, "sig": math.sqrt(5)},
                "expressions": [
                    {"expr": "poisson_pmf(x, lam)", "label": "Poisson PMF", "discrete": True},
                    {"expr": "normpdf(x, lam, sig)", "label": "Normal Approx", "discrete": False},
                ],
            },
        })
        self.assertTrue(ok_mix, err_mix)
        ctr_mix = build_task_contract("Compare Poisson PMF with Normal PDF approximation on one graph")
        aligned_mix, reason_mix = verify_visual_contract_alignment(comp_mix, ctr_mix.primary_visual_deliverable(), ctr_mix)
        self.assertTrue(aligned_mix, reason_mix)

    def test_dataset_none_preservation_and_metric_mismatch_guard(self):
        ctr = build_task_contract("Draw a bar chart of revenue: A = 10, B = n/a, C = 30")
        dv = ctr.primary_visual_deliverable()
        self.assertIsNotNone(dv)
        self.assertEqual(dv.equation_or_dataset.get("labels"), ["A", "B", "C"])
        self.assertEqual(dv.equation_or_dataset.get("values"), [10.0, None, 30.0])

        ok_missing, comp_missing, err_missing = validate_visual_component({
            "type": "bar_chart",
            "title": "Revenue",
            "data": {"labels": ["A", "B", "C"], "series": [{"name": "Revenue", "values": [10.0, None, 30.0]}]},
        })
        self.assertTrue(ok_missing, err_missing)
        aligned_m, reason_m = verify_visual_contract_alignment(comp_missing, dv, ctr)
        self.assertTrue(aligned_m, reason_m)

        # Ranking criterion (largest economies = GDP) while plotting Population must reject GDP numbers
        ctr_pop = build_task_contract("Draw a population bar graph comparing the five largest economies in the world.")
        ok_gdp, comp_gdp, _ = validate_visual_component({
            "type": "bar_chart",
            "title": "Top 5 Largest Economies Nominal GDP",
            "data": {
                "labels": ["USA", "China", "Germany", "Japan", "India"],
                "unit": "USD trillion",
                "source_note": "Historical est.",
                "series": [{"name": "Nominal GDP (USD Trillion)", "values": [27.3, 17.7, 4.5, 4.2, 3.6]}],
            },
        })
        self.assertTrue(ok_gdp)
        aligned_gdp, reason_gdp = verify_visual_contract_alignment(comp_gdp, ctr_pop.primary_visual_deliverable(), ctr_pop)
        self.assertFalse(aligned_gdp)
        self.assertIn("plotted", reason_gdp.lower())

    def test_scope_boundary_unresolved_and_placeholder_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_p = Path(tmp) / "dm26-tut1112.pdf"
            _build_minimal_two_page_pdf(pdf_p)
            # Request Tutorial 1 when only Tutorial 11 and Tutorial 12 exist -> exact boundary unresolved
            b_unres = build_grounded_document_context(
                [{"name": "dm26-tut1112.pdf", "path": str(pdf_p)}],
                command="Solve all questions from Tutorial 1",
            )
            man_u = b_unres["manifest"]
            self.assertEqual(man_u["expected_items"], [])
            self.assertTrue(man_u.get("unresolved_scopes"))

            b_tut11 = build_grounded_document_context(
                [{"name": "dm26-tut1112.pdf", "path": str(pdf_p)}],
                command="Solve Q1 and Q2 from Tutorial 11 with step by step explanation",
            )
            placeholder_ans = "### Question 1\nPlaceholder solution will be provided later.\n\n### Question 2\nLeft as an exercise."
            cov_ph = evaluate_document_coverage(b_tut11["manifest"], placeholder_ans, required_formatting="step-by-step")
            self.assertEqual(cov_ph["substantive_count"], 0)
            self.assertGreaterEqual(len(cov_ph["incomplete_items"]), 2)

    def test_trim_messages_enforces_budget_under_8_messages(self):
        from core.orchestrator import Orchestrator
        big = "x " * 1200  # ~600 tokens each
        msgs = [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": big},
            {"role": "assistant", "content": big},
            {"role": "user", "content": "Follow-up concise question"},
        ]
        trimmed = Orchestrator._trim_messages(msgs, token_budget=400)
        self.assertLess(len(trimmed), len(msgs))
        self.assertEqual(trimmed[0]["role"], "system")
        self.assertEqual(trimmed[-1]["content"], "Follow-up concise question")


if __name__ == "__main__":
    unittest.main()

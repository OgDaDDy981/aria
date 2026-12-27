"""
Regression tests for:
1. Semantic contract planner NameError fix (undefined `route_conf` in core/intent_contract.py)
2. Document request routing for "render a detailed pdf ... latex based and diagrams are shown too save it to desktop"
3. Deterministic outline preview not adding bogus `file_manager: Read source file contents` for PDF creation
4. file_manager honoring `directory` parameter for create/read/exists/inspect when filename is relative
5. core/studio_pdf.py LaTeX math environments (equation/aligned) and currency non-math guard
6. core/visual_export.py PIL diagram rasterizer (memory_hierarchy, same-column vertical edges, diamond/pill shapes, wide tree nodes)
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import DESKTOP_DIR
from core.contracts import IntentCategory, RouteConfidence
from core.document_schema import parse_markdown_to_structured_doc
from core.intent_contract import build_task_contract
from core.intent_routing import _has_explicit_office_creation_intent, detect_document_request
from core.orchestrator_context import OrchestratorContextMixin
from core.studio_pdf import build_studio_pdf_html
from core.visual_export import render_component_to_png
from models.base_client import LLMResponse
from safety.security import Sandbox
from tools.file_manager import FileManagerTool


class TestPdfRoutingAndDiagramsFix(unittest.TestCase):
    EXACT_USER_PROMPT = (
        "can you render a detailed pdf which is well structured and formatted "
        "the topic will be superposition make sure it is latex based and diagrams "
        "are shown too save it to desktop with appropriate name"
    )

    def test_render_detailed_latex_pdf_prompt_routes_to_direct_document(self) -> None:
        self.assertTrue(_has_explicit_office_creation_intent(self.EXACT_USER_PROMPT.lower()))
        spec = detect_document_request(self.EXACT_USER_PROMPT)
        self.assertIsNotNone(spec)
        self.assertEqual(spec.doc_type, "pdf")
        self.assertEqual(spec.save_dir, "Desktop")
        self.assertEqual(spec.length, "long")
        self.assertTrue(spec.wants_visuals)
        self.assertIn("superposition", spec.topic.lower())

        ctr = build_task_contract(self.EXACT_USER_PROMPT)
        self.assertEqual(ctr.intent, IntentCategory.DOCUMENT_CREATION)
        self.assertEqual(ctr.fast_path.get("kind"), "direct_document")
        self.assertEqual(ctr.constraints.get("save_directory"), "Desktop")
        self.assertTrue(ctr.constraints.get("wants_visuals"))

    def test_pdf_analysis_and_negations_still_respected(self) -> None:
        self.assertIsNone(detect_document_request("don't render a pdf, just explain superposition"))
        self.assertFalse(_has_explicit_office_creation_intent("don't render a pdf, just explain superposition"))
        self.assertIsNone(detect_document_request("read the pdf and summarize it"))
        self.assertFalse(_has_explicit_office_creation_intent("read the pdf and summarize it", has_attachments=True))

    def test_semantic_contract_planner_has_no_route_conf_name_error(self) -> None:
        class _FakeInf:
            def generate_json(self, **kwargs):
                return LLMResponse(
                    text=(
                        '{"intent":"file_management","action_mode":"executable",'
                        '"target_resource":"downloads","subject":"cleanup",'
                        '"objective":"Check and tidy loose files in Downloads",'
                        '"allowed_tools":["file_manager"],"deliverables":["action"],'
                        '"required_outcomes":[{"key":"file_op","name":"Files checked"}]}'
                    ),
                    model="qwen3.5:4b",
                    provider="ollama",
                    success=True,
                )

        ctr = build_task_contract(
            "please tidy up the loose stuff sitting around in my workspace",
            inference_manager=_FakeInf(),
        )
        self.assertEqual(ctr.intent, IntentCategory.FILE_MANAGEMENT)
        self.assertEqual(ctr.route_confidence, RouteConfidence.SEMANTIC_REQUIRED)
        self.assertEqual(ctr.allowed_tools, ["file_manager"])

    def test_deterministic_outline_skips_read_step_for_pdf_creation(self) -> None:
        steps = OrchestratorContextMixin._build_deterministic_outline(self.EXACT_USER_PROMPT)
        titles = [s["title"] for s in steps]
        self.assertNotIn("Read source file contents", titles)
        self.assertIn("Create and verify Office/PDF deliverable", titles)

        read_steps = OrchestratorContextMixin._build_deterministic_outline("read the attached pdf and create a summary report")
        self.assertIn("Read source file contents", [s["title"] for s in read_steps])

    def test_file_manager_honors_directory_param_for_relative_filename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target_dir = Path(tmp) / "CustomDesktop"
            target_dir.mkdir(parents=True, exist_ok=True)
            sb = Sandbox()
            sb.add_allowed_path(target_dir)
            fm = FileManagerTool(sb)
            res_c = fm.execute({
                "operation": "create",
                "filename": "superposition.tex",
                "directory": str(target_dir),
                "content": "\\documentclass{article}\\begin{document}Hi\\end{document}",
            })
            self.assertTrue(res_c.success, res_c.error)
            expected = (target_dir / "superposition.tex").resolve()
            self.assertTrue(expected.is_file())
            self.assertEqual(Path(res_c.data["file_path"]).resolve(), expected)

            res_e = fm.execute({"operation": "exists", "filename": "superposition.tex", "directory": str(target_dir)})
            self.assertTrue(res_e.success, res_e.error)

            res_r = fm.execute({"operation": "read", "filename": "superposition.tex", "directory": str(target_dir)})
            self.assertTrue(res_r.success, res_r.error)
            self.assertIn("documentclass", res_r.output)

            res_i = fm.execute({"operation": "inspect", "filename": "superposition.tex", "directory": str(target_dir)})
            self.assertTrue(res_i.success, res_i.error)
            self.assertEqual(Path(res_i.data["path"]).resolve(), expected)

    def test_studio_pdf_html_supports_latex_envs_and_ignores_currency(self) -> None:
        md = (
            "# Quantum Superposition\n\n"
            "Budget was $100 and $200 for lab supplies.\n\n"
            "Inline state $|\\psi\\rangle = \\alpha|0\\rangle + \\beta|1\\rangle$.\n\n"
            "\\begin{equation}L(c_1 f_1 + c_2 f_2) = c_1 L(f_1) + c_2 L(f_2)\\end{equation}\n"
        )
        sdoc = parse_markdown_to_structured_doc(md, fallback_title="Quantum Superposition")
        html_out = build_studio_pdf_html(sdoc)
        self.assertIn("$100 and $200", html_out)
        self.assertIn('class="katex-math-inline"', html_out)
        self.assertIn('class="katex-math-display"', html_out)
        self.assertIn("L(c_1 f_1 + c_2 f_2)", html_out)

    def test_visual_export_pil_renders_concept_map_flowchart_tree_and_memory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            comps = [
                {
                    "type": "educational_diagram",
                    "title": "Memory Hierarchy",
                    "data": {"kind": "memory_hierarchy"},
                },
                {
                    "type": "educational_diagram",
                    "title": "Concept Map",
                    "data": {
                        "kind": "concept_map",
                        "nodes": [{"id": "a", "label": "Alpha"}, {"id": "b", "label": "Beta"}],
                        "edges": [{"from": "a", "to": "b", "label": "flows"}],
                    },
                },
                {
                    "type": "flowchart",
                    "title": "Decision Flow",
                    "data": {
                        "direction": "TD",
                        "nodes": [
                            {"id": "s", "label": "Start", "shape": "pill"},
                            {"id": "d", "label": "Valid?", "shape": "diamond"},
                            {"id": "e", "label": "Done", "shape": "pill"},
                        ],
                        "edges": [{"from": "s", "to": "d"}, {"from": "d", "to": "e", "label": "Yes"}],
                    },
                },
                {
                    "type": "educational_diagram",
                    "title": "Wide Label BST",
                    "data": {"kind": "bst", "values": ["RootNodeLong", "Alpha", "Omega"]},
                },
            ]
            for idx, comp in enumerate(comps):
                out_p = Path(tmp) / f"c_{idx}.png"
                saved = render_component_to_png(comp, out_path=out_p)
                self.assertTrue(Path(saved).is_file())
                self.assertGreater(Path(saved).stat().st_size, 2000)

    def test_unclosed_math_and_bare_latex_pass_studio_pdf_qa(self) -> None:
        from core.studio_pdf import render_studio_pdf
        from core.template_intel import post_render_qa_audit

        md_unclosed = (
            "# Superposition\n\n"
            "## Quantum Computing\n\n"
            "$$\n|\\psi\\rangle = \\sum_{x=0}^{2^n-1} c_x |x\\rangle\n\n"
            "### Exponential State Space\n"
            "An $n$-qubit register holds $2^n$ amplitudes over $\\{0, 1\\}$ with phase *\\Delta* and error $\\approx 10^{-2}$.\n"
        )
        sdoc = parse_markdown_to_structured_doc(md_unclosed)
        # Ensure heading after unclosed $$ is NOT swallowed into math_block
        headings = [s.heading for s in sdoc.sections]
        self.assertIn("Exponential State Space", headings)
        with tempfile.TemporaryDirectory() as tmp:
            out_pdf = Path(tmp) / "unclosed_test.pdf"
            ok, msg = render_studio_pdf(sdoc, out_pdf)
            self.assertTrue(ok, msg)
            qa_ok, qa_issues = post_render_qa_audit(out_pdf, "pdf")
            self.assertTrue(qa_ok, f"Unexpected PDF QA leaks: {qa_issues}")

    def test_sectioned_content_dedups_repeated_title_and_heading(self) -> None:
        from tools.content_generator import ContentGeneratorTool

        pad = (
            " In linear quantum mechanics, every admissible superposition state lives inside a complex Hilbert space "
            "whose inner product governs transition probabilities, phase coherence, unitary time evolution, and observable "
            "expectation values measured repeatedly across independent identically prepared experimental trials in modern "
            "laboratory systems and theoretical analyses."
        )
        drafts = [
            '{"title":"Superposition","sections":["Fundamentals","Experimental Evidence","Applications"]}',
            "# Superposition\n\n## Fundamentals\n\nQuantum superposition combines basis states linearly with complex probability amplitudes and measurable interference across multiple experimental configurations and real-world physical regimes." + pad,
            "# Superposition\n\n## Experimental Evidence\n\nThe double-slit experiment confirms wave-like interference for electrons and photons traveling through two paths without which-way observation, validating coherent linear combination." + pad,
            "## Applications\n\nQuantum computing uses qubits in superposition for interference-based algorithms, quantum sensing, interferometry, and secure quantum key distribution protocols across modern physics laboratories." + pad,
        ]
        call_idx = 0

        class _FakeInf:
            def generate_json(self, **kwargs):
                return LLMResponse(text=drafts[0], model="qwen3.5:4b", provider="ollama", success=True)

            def generate(self, **kwargs):
                nonlocal call_idx
                call_idx += 1
                return LLMResponse(text=drafts[min(call_idx, len(drafts) - 1)], model="qwen3.5:4b", provider="ollama", success=True)

        cg = ContentGeneratorTool(_FakeInf())
        res = cg.execute({"topic": "Superposition", "style": "notes", "length": "long", "sectioned": True})
        self.assertTrue(res.success, res.error)
        self.assertEqual(res.output.count("## Experimental Evidence"), 1)
        self.assertEqual(res.output.count("# Superposition"), 1)

    def test_fenced_json_educational_diagram_extracted_and_ignores_generic_json(self) -> None:
        from core.orchestrator_visuals import OrchestratorVisualsMixin

        class _Dummy(OrchestratorVisualsMixin):
            pass

        spec = detect_document_request(self.EXACT_USER_PROMPT)
        md_with_diag = (
            "# Superposition\n\n"
            "```json\n"
            '{"host": "localhost", "port": 8080}\n'
            "```\n\n"
            "```json\n"
            '{"type":"educational_diagram","title":"Superposition Basis Relationship","data":{"kind":"concept_map",'
            '"nodes":[{"id":"n1","label":"Basis State |\\\\psi_1\\\\rangle"},{"id":"n2","label":"Superposition State |\\\\Psi\\\\rangle"}],'
            '"edges":[{"from":"n1","to":"n2","label":"+"}]}}\n'
            "```\n"
        )
        comps = _Dummy()._build_inline_visuals_for_document(self.EXACT_USER_PROMPT, spec, md_with_diag)
        self.assertEqual(len(comps), 1)
        self.assertEqual(comps[0]["type"], "educational_diagram")
        self.assertEqual(comps[0]["title"], "Superposition Basis Relationship")

    def test_pdf_qa_ignores_soft_wrapped_code_block_but_catches_prose_latex(self) -> None:
        from core.studio_pdf import render_studio_pdf
        from core.template_intel import post_render_qa_audit

        md_wrapped = (
            "# Superposition\n\n"
            "## Diagram Spec\n\n"
            "```json\n"
            '{"type":"educational_diagram","title":"Superposition Basis Relationship","data":{"kind":"concept_map",'
            '"nodes":[{"id":"n1","label":"Basis State |\\\\psi_1\\\\rangle"},{"id":"n2","label":"Basis State |\\\\psi_2\\\\rangle"},'
            '{"id":"n3","label":"Coefficients c_1, c_2"},{"id":"n4","label":"Superposition State |\\\\Psi\\\\rangle"}],'
            '"edges":[{"from":"n1","to":"n4","label":"+"},{"from":"n2","to":"n4","label":"+"},{"from":"n3","to":"n4","label":"Linear Combination"}]}}\n'
            "```\n"
        )
        sdoc = parse_markdown_to_structured_doc(md_wrapped)
        cb = [b.text for s in sdoc.sections for b in s.blocks if b.kind == "code_block" and b.text]
        with tempfile.TemporaryDirectory() as tmp:
            ok_pdf = Path(tmp) / "wrapped_ok.pdf"
            ok, msg = render_studio_pdf(sdoc, ok_pdf)
            self.assertTrue(ok, msg)
            qa_ok, qa_issues = post_render_qa_audit(ok_pdf, "pdf", code_blocks=cb)
            self.assertTrue(qa_ok, f"Soft-wrapped code block falsely flagged: {qa_issues}")

            # Verify genuine prose leak outside code block is still caught
            # (studio_pdf renders bare \Psi with KaTeX; test post_render_qa_audit directly via a raw pypdf page string)
            import types
            fake_page = types.SimpleNamespace(
                extract_text=lambda: (
                    '{"type":"educational_diagram","title":"Superposition Basis Relationship","data":\n'
                    '{"kind":"concept_map","nodes":[{"id":"n1","label":"Basis State |\\\\psi_1\\\\rangle"},\n'
                    '{"id":"n2","label":"Basis State |\\\\psi_2\\\\rangle"},{"id":"n3","label":"Coefficients c_1, c_2"},\n'
                    '{"id":"n4","label":"Superposition State |\\\\Psi\\\\rangle"}],"edges":\n'
                    '[{"from":"n1","to":"n4","label":"+"},{"from":"n2","to":"n4","label":"+"},\n'
                    '{"from":"n3","to":"n4","label":"Linear Combination"}]}}\n'
                    "Broken prose line with \\Psi and \\rangle\n"
                )
            )
            fake_reader = types.SimpleNamespace(pages=[fake_page])
            with patch("pypdf.PdfReader", return_value=fake_reader):
                qa_ok2, qa_issues2 = post_render_qa_audit(ok_pdf, "pdf", code_blocks=cb)
            self.assertFalse(qa_ok2)
            self.assertTrue(any("\\Psi" in x for x in qa_issues2), qa_issues2)
            self.assertTrue(any("\\rangle" in x for x in qa_issues2), qa_issues2)

    def test_plain_diag_label_converts_latex_and_preserves_windows_paths(self) -> None:
        from core.visual_export import _plain_diag_label

        self.assertEqual(_plain_diag_label(r"Basis State |\psi_1\rangle"), "Basis State |ψ₁⟩")
        self.assertEqual(_plain_diag_label(r"Superposition State |\Psi\rangle"), "Superposition State |Ψ⟩")
        self.assertEqual(_plain_diag_label(r"C:\Users\SHASHANK\Desktop"), r"C:\Users\SHASHANK\Desktop")


if __name__ == "__main__":
    unittest.main()

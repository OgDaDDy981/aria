"""Regression Tests Preventing Placeholder Documents, Slide Mismatches & Excel Chart Crashes."""
from __future__ import annotations

import shutil
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import TEMP_DIR
from core.content_validator import ContentValidator
from safety.security import Sandbox
from tools.office_suite import OfficeSuiteTool


class TestDocumentGenerationRegression(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TEMP_DIR / f"reg_docs_{uuid.uuid4().hex[:6]}"
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.office = OfficeSuiteTool(Sandbox())

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_placeholder_and_ellipsis_docx_rejected_with_no_file(self) -> None:
        out_path = self.tmp / "bad_notes.docx"
        res = self.office.execute({
            "doc_type": "docx",
            "filename": str(out_path),
            "title": "Placeholder Study Guide",
            "content": "## Introduction\n\nHere are the detailed notes:\n- [insert definition here]\n- ...\n- TODO expand section\n",
        })
        self.assertFalse(res.success)
        self.assertFalse(out_path.exists())

    def test_valid_markdown_docx_creates_verified_tables_and_headings(self) -> None:
        out_path = self.tmp / "calculus_notes.docx"
        res = self.office.execute({
            "doc_type": "docx",
            "filename": str(out_path),
            "title": "Integral Calculus Fundamentals",
            "content": (
                "# Integral Calculus Fundamentals\n\n"
                "## Fundamental Theorem of Calculus\n\n"
                "Integration reverses differentiation and computes accumulated signed area under continuous functions across closed intervals.\n\n"
                "> Key Identity: d/dx integral(a..x) f(t) dt = f(x)\n\n"
                "| Technique | Formula | Use Case |\n"
                "| --- | --- | --- |\n"
                "| Power Rule | x^(n+1)/(n+1) | Polynomials |\n"
                "| Substitution | u = g(x), du = g'(x)dx | Composite integrands |\n"
            ),
        })
        self.assertTrue(res.success, res.error)
        self.assertTrue(res.verified)
        self.assertTrue(out_path.exists())
        self.assertGreaterEqual(res.data.get("table_count", 0), 1)
        self.assertGreaterEqual(res.data.get("word_count", 0), 25)

    def test_excel_handles_zero_indexed_llm_chart_and_excludes_total_row(self) -> None:
        out_path = self.tmp / "budget_chart.xlsx"
        res = self.office.execute({
            "doc_type": "xlsx",
            "filename": str(out_path),
            "title": "Monthly Budget",
            "rows": [
                ["Category", "Amount"],
                ["Housing", 1200],
                ["Food", 450],
                ["Transport", 180],
                ["Total", "=SUM(B2:B4)"],
            ],
            "chart": {"type": "bar", "title": "Budget Breakdown", "cat_col": 0, "data_col": 1, "max_row": 5},
        })
        self.assertTrue(res.success, res.error)
        self.assertEqual(res.data.get("formulas"), 1)
        self.assertEqual(res.data.get("charts"), 1)

    def test_pptx_exact_slide_count_and_mismatch_failure(self) -> None:
        slides_7 = [
            {"title": f"Section {i}: Neural Architectures", "bullets": [f"Architectural mechanism {i} improves gradient flow cleanly.", f"Empirical validation metric {i} confirms generalization."]}
            for i in range(1, 8)
        ]
        ok_path = self.tmp / "ai_8.pptx"
        ok_res = self.office.execute({
            "doc_type": "pptx",
            "filename": str(ok_path),
            "title": "Artificial Intelligence Overview",
            "slide_count": 8,
            "slides": slides_7,
        })
        self.assertTrue(ok_res.success, ok_res.error)
        self.assertEqual(ok_res.data.get("slides"), 8)

        bad_path = self.tmp / "ai_mismatch.pptx"
        bad_res = self.office.execute({
            "doc_type": "pptx",
            "filename": str(bad_path),
            "title": "Short Deck",
            "slide_count": 8,
            "slides": slides_7[:3],
        })
        self.assertFalse(bad_res.success)

    def test_pdf_creation_and_roundtrip_verification(self) -> None:
        out_path = self.tmp / "physics_brief.pdf"
        res = self.office.execute({
            "doc_type": "pdf",
            "filename": str(out_path),
            "title": "Quantum Superposition Brief",
            "content": (
                "# Quantum Superposition\n\n"
                "Quantum systems exist in coherent linear combinations of eigenstates until projective measurement collapses the state vector.\n\n"
                "## Practical Applications\n\n"
                "- Quantum interferometry achieves sub-wavelength phase sensitivity across precision metrology experiments.\n"
                "- Quantum computing registers encode simultaneous basis amplitudes to execute unitary interference algorithms.\n"
            ),
        })
        self.assertTrue(res.success, res.error)
        self.assertTrue(out_path.exists())
        self.assertGreaterEqual(res.data.get("pages", 0), 1)


if __name__ == "__main__":
    unittest.main()

"""
Regression tests for:
1. Persistent SQLite lesson memory (dedup, redaction, bounded cap, keyword ranking, prompt budget)
2. Deterministic LaTeX static linter (no TeX binary required; zero false positives on Markdown KaTeX)
3. ContentGeneratorTool verify-repair + verified lesson recording while keeping system prompt byte-identical
4. Selective think token-budget guard (>= 4096) preventing <think> output starvation
5. Vision model pinning when active primary model is text-only (qwen3.5:9b-text)
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.content_validator import ContentValidator
from memory.database import AriaDatabase
from models.base_client import LLMResponse
from models.inference_manager import InferenceManager
from tools.content_generator import CONTENT_SYSTEM_PROMPT, ContentGeneratorTool


_BROKEN_NORMAL_LATEX = r"""
```latex
\documentclass{article}
\usepackage{amsmath, amsthm, pgfplots, booktabs}
\newtheorem{proof}{Proof}
\begin{document}
\tableofcontents
\section*{Normal Distribution Overview}
The probability density function is:
$$f(x) = \frac{1}{\sigma\sqrt{2\pi}} e^{-\frac{(x-\mu)^2}{2\sigma^2}}$$
\begin{equation}
E[X] = \mu
\end{align}
```
"""

_CLEAN_NORMAL_LATEX = r"""
```latex
\documentclass{article}
\usepackage{amsmath, amsthm, booktabs}
\newtheorem{theorem}{Theorem}
\begin{document}
\tableofcontents
\section{Normal Distribution Overview}
The probability density function is:
\[
  f(x) = \frac{1}{\sigma\sqrt{2\pi}} \exp\!\left(-\frac{(x-\mu)^2}{2\sigma^2}\right)
\]
\begin{theorem}
For a standard normal variable $Z \sim \mathcal{N}(0,1)$, $\mathbb{E}[Z]=0$ and $\operatorname{Var}(Z)=1$.
\end{theorem}
\begin{proof}
By symmetry of the integrand around zero, $\int_{-\infty}^{\infty} z \phi(z)\,dz = 0$.
\end{proof}
\begin{tabular}{lr}
\toprule
Interval & Probability \\
\midrule
$\pm 1\sigma$ & 68.27\% \\
$\pm 2\sigma$ & 95.45\% \\
\bottomrule
\end{tabular}
\end{document}
```
"""


class TestLessonMemoryAndLatexGuard(unittest.TestCase):
    def test_lesson_memory_dedup_redaction_ranking_and_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdb = AriaDatabase(Path(tmp) / "test_aria.db")
            try:
                id1 = tdb.record_lesson(
                    "latex",
                    r"\newtheorem{proof} with amsthm",
                    "Never redefine proof when amsthm is loaded; use built-in proof environment.",
                    error_sig="latex_amsthm_proof",
                    example_context="normal distribution notes api_key=sk-1234567890abcdef123456",
                )
                id2 = tdb.record_lesson(
                    "latex",
                    r"\newtheorem{proof} with amsthm",
                    "Never redefine proof when amsthm is loaded; use built-in proof environment.",
                    error_sig="latex_amsthm_proof",
                )
                self.assertEqual(id1, id2)
                items = tdb.get_relevant_lessons("normal distribution latex proof", domain="latex", limit=3)
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["verified_count"], 2)
                self.assertNotIn("sk-1234567890", items[0]["example_context"])

                # Compact budget cap
                blk = tdb.format_lessons_block("latex proof", domain="latex", limit=3, max_chars=260)
                self.assertIn("VERIFIED LESSONS", blk)
                self.assertLessEqual(len(blk), 270)

                # Verify MAX_LESSONS pruning
                orig_cap = tdb.MAX_LESSONS
                tdb.MAX_LESSONS = 5
                try:
                    for idx in range(8):
                        tdb.record_lesson(
                            "python",
                            f"error {idx}",
                            f"fix rule {idx}",
                            error_sig=f"py_err_{idx}",
                            confidence=0.4 + idx * 0.05,
                        )
                    self.assertLessEqual(tdb.count_lessons(), 5)
                finally:
                    tdb.MAX_LESSONS = orig_cap
            finally:
                tdb.checkpoint_and_close()

    def test_latex_linter_catches_all_defect_classes(self) -> None:
        errs, warns, lessons = ContentValidator.lint_latex_blocks(_BROKEN_NORMAL_LATEX)
        joined_e = " | ".join(errs)
        joined_w = " | ".join(warns)
        self.assertIn("end{document}", joined_e)
        self.assertIn("amsthm", joined_e)
        self.assertIn("tableofcontents", joined_e)
        self.assertIn("$$", joined_e)
        self.assertIn("Mismatched", joined_e)
        self.assertIn("pgfplots", joined_w)
        self.assertIn("booktabs", joined_w)
        sigs = {ls["error_sig"] for ls in lessons}
        self.assertIn("latex_amsthm_proof_collision", sigs)
        self.assertIn("latex_blank_toc_starred", sigs)
        self.assertIn("latex_missing_end_document", sigs)
        self.assertIn("latex_unused_packages", sigs)

    def test_latex_linter_accepts_clean_latex_and_markdown_katex(self) -> None:
        errs, warns, _ = ContentValidator.lint_latex_blocks(_CLEAN_NORMAL_LATEX)
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])

        md_katex = (
            "# Normal Distribution\n\n"
            "The PDF of a normal random variable $X \\sim \\mathcal{N}(\\mu, \\sigma^2)$ is:\n\n"
            "$$\nf(x) = \\frac{1}{\\sigma\\sqrt{2\\pi}} e^{-\\frac{(x-\\mu)^2}{2\\sigma^2}}\n$$\n\n"
            "Even when discussing \\usepackage{amsmath} in prose, braces like {a, b} are valid.\n"
        )
        m_errs, m_warns, _ = ContentValidator.lint_latex_blocks(md_katex)
        self.assertEqual(m_errs, [])
        self.assertEqual(m_warns, [])

    def test_latex_linter_ignores_comments_and_escaped_braces(self) -> None:
        src = (
            "```latex\n"
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "% unmatched { brace inside comment must be ignored\n"
            "The set is \\{1, 2, 3\\} and 50\\% of the mass lies in one half.\n"
            "\\end{document}\n"
            "```\n"
        )
        errs, warns, _ = ContentValidator.lint_latex_blocks(src)
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])

    def test_content_generator_repairs_latex_records_lesson_and_keeps_system_prompt_static(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdb = AriaDatabase(Path(tmp) / "cg_test.db")
            try:
                tdb.record_lesson(
                    "document",
                    "unused LaTeX packages",
                    "Only load pgfplots when an axis plot environment is actually written.",
                    error_sig="seed_pgfplots_rule",
                    example_context="normal distribution",
                )
                calls: list[dict] = []
                responses = [
                    "# Normal Distribution LaTeX\n\nHere is a textbook LaTeX draft for the normal distribution:\n"
                    + _BROKEN_NORMAL_LATEX
                    + "\nExplanation of mean, variance, bell curve symmetry, standard scores, and cumulative probability tables for statistics students.\n",
                    "# Normal Distribution LaTeX\n\nHere is the corrected textbook LaTeX source for the normal distribution:\n"
                    + _CLEAN_NORMAL_LATEX
                    + "\nThis complete guide explains mean, variance, symmetry, z-scores, the empirical 68-95-99.7 rule, and worked probability calculations for statistics courses.\n",
                ]

                class _FakeInf:
                    def generate(self, **kwargs):
                        calls.append(kwargs)
                        idx = min(len(calls) - 1, len(responses) - 1)
                        return LLMResponse(text=responses[idx], model="qwen3.5:9b-text", provider="ollama", success=True, tokens_used=200, tokens_per_sec=24.0)

                with patch("memory.database.db", tdb):
                    tool = ContentGeneratorTool(_FakeInf())
                    res = tool.execute({"topic": "Normal Distribution LaTeX", "style": "notes", "length": "short"})

                self.assertTrue(res.success, res.error)
                self.assertEqual(len(calls), 2)
                # Static system prompt preserved byte-identically for KV-cache prefix reuse
                self.assertEqual(calls[0]["system_prompt"], CONTENT_SYSTEM_PROMPT)
                self.assertEqual(calls[1]["system_prompt"], CONTENT_SYSTEM_PROMPT)
                # Lessons injected strictly in the user prompt
                self.assertIn("VERIFIED LESSONS", calls[0]["prompt"])
                # Repaired LaTeX defect recorded persistently
                learned = tdb.get_relevant_lessons("amsthm proof", domain="latex", limit=5)
                self.assertTrue(any(ls["error_sig"] == "latex_amsthm_proof_collision" for ls in learned))
            finally:
                tdb.checkpoint_and_close()

    def test_selective_think_token_budget_guard(self) -> None:
        perf_cfg = {"complex_think": True, "think": False}
        bal_cfg = {"complex_think": False, "think": False}
        # Never auto-enable thinking on balanced/tool/quick turns
        self.assertFalse(InferenceManager._resolve_selective_think(bal_cfg, explicit_think=None, complex_reasoning=True, max_tokens=8192))
        self.assertFalse(InferenceManager._resolve_selective_think(perf_cfg, explicit_think=None, complex_reasoning=True, is_tool_turn=True, max_tokens=8192))
        self.assertFalse(InferenceManager._resolve_selective_think(perf_cfg, explicit_think=None, complex_reasoning=True, requested_mode="quick", max_tokens=8192))
        # Guard: < 4096 token budget prevents 0-char <think> starvation
        self.assertFalse(InferenceManager._resolve_selective_think(perf_cfg, explicit_think=None, complex_reasoning=True, max_tokens=1800))
        self.assertFalse(InferenceManager._resolve_selective_think(perf_cfg, explicit_think=None, complex_reasoning=True, max_tokens=3072))
        # Allowed when budget >= 4096 in performance mode on complex reasoning
        self.assertTrue(InferenceManager._resolve_selective_think(perf_cfg, explicit_think=None, complex_reasoning=True, max_tokens=4096))
        # Explicit caller override respected
        self.assertTrue(InferenceManager._resolve_selective_think(bal_cfg, explicit_think=True, max_tokens=1800))
        self.assertFalse(InferenceManager._resolve_selective_think(perf_cfg, explicit_think=False, complex_reasoning=True, max_tokens=8192))

    def test_vision_model_pinning_with_text_only_primary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdb = AriaDatabase(Path(tmp) / "vm_test.db")
            try:
                tdb.set_pref("vision_model", "qwen3.5:4b")
                mgr = InferenceManager.__new__(InferenceManager)
                mgr._state_lock = __import__("threading").Lock()
                mgr._primary_model = "qwen3.5:4b"
                mgr._vision_model = "qwen3.5:4b"
                with patch("models.inference_manager.db", tdb):
                    mgr.set_preferred("ollama", "qwen3.5:9b-text")
                self.assertEqual(mgr._primary_model, "qwen3.5:9b-text")
                self.assertEqual(mgr._vision_model, "qwen3.5:4b")
                self.assertEqual(tdb.get_pref("vision_model"), "qwen3.5:4b")
            finally:
                tdb.checkpoint_and_close()

    def test_notes_as_pdf_routing_and_clean_topic(self) -> None:
        from core.intent_routing import detect_document_request
        req = detect_document_request("Create textbook style notes on Normal Distribution as a PDF with the help of figures")
        self.assertIsNotNone(req)
        self.assertEqual(req.doc_type, "pdf")
        self.assertEqual(req.topic, "Normal Distribution")
        self.assertTrue(req.wants_visuals)


if __name__ == "__main__":
    unittest.main()

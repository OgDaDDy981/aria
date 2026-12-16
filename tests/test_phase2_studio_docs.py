"""Phase 2 Verification: Template Intelligence, Studio PPTX/DOCX/PDF, Web Images QA & Multi-Doc Synthesis."""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config as cfg_mod
from core.document_intel import synthesize_multi_document_bundle
from core.template_intel import (
    compile_template_blueprint,
    fit_slides_to_slot_budgets,
    post_render_qa_audit,
)
from core.visual_export import render_component_to_png
from memory.database import AriaDatabase
from safety.security import Sandbox
from tools.office_suite import OfficeSuiteTool
from tools.web_images import fetch_web_images, is_watermarked_or_blocked_url, should_use_vector_diagram


def _png_bytes(w: int, h: int, color: tuple[int, int, int] = (40, 90, 140)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


class TestPhase2StudioDocs(unittest.TestCase):
    def setUp(self) -> None:
        self.sb = Sandbox()
        self.office = OfficeSuiteTool(self.sb)

    def test_a_pptx_blueprint_untagged_fill_and_single_slide_revision(self) -> None:
        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.enum.shapes import MSO_SHAPE
        from pptx.util import Inches, Pt

        uid = uuid.uuid4().hex[:8]
        tpl_p = cfg_mod.TEMP_DIR / f"untagged_tpl_{uid}.pptx"
        out_p = cfg_mod.DOCUMENTS_DIR / f"filled_untagged_{uid}.pptx"
        logo_p = cfg_mod.TEMP_DIR / f"logo_{uid}.png"
        photo_p = cfg_mod.TEMP_DIR / f"photo_{uid}.png"
        swap_p = cfg_mod.TEMP_DIR / f"swap_{uid}.png"
        vis_p = cfg_mod.TEMP_DIR / f"dna_vis_{uid}.png"

        logo_p.write_bytes(_png_bytes(200, 100, (200, 170, 118)))
        photo_p.write_bytes(_png_bytes(800, 600, (55, 110, 85)))
        swap_p.write_bytes(_png_bytes(800, 600, (140, 80, 60)))

        try:
            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)
            blank = prs.slide_layouts[6]

            # Slide 0: Untagged cover with protected small top logo
            s0 = prs.slides.add_slide(blank)
            bg0 = s0.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(13.333), Inches(7.5))
            bg0.fill.solid()
            bg0.fill.fore_color.rgb = RGBColor(18, 28, 45)
            s0.shapes.add_picture(str(logo_p), Inches(0.4), Inches(0.25), width=Inches(1.1), height=Inches(0.45))
            t0 = s0.shapes.add_textbox(Inches(1.2), Inches(1.4), Inches(10.0), Inches(1.2))
            r0 = t0.text_frame.paragraphs[0].add_run()
            r0.text = "Template Main Title"
            r0.font.size = Pt(34)
            r0.font.name = "Georgia"
            r0.font.color.rgb = RGBColor(240, 240, 240)
            sub0 = s0.shapes.add_textbox(Inches(1.2), Inches(3.8), Inches(9.0), Inches(0.8))
            sr0 = sub0.text_frame.paragraphs[0].add_run()
            sr0.text = "Template Subtitle Placeholder"
            sr0.font.size = Pt(16)
            sr0.font.color.rgb = RGBColor(200, 170, 118)

            # Slide 1: Untagged image_split slide + protected bottom footer
            s1 = prs.slides.add_slide(blank)
            s1.shapes.add_picture(str(logo_p), Inches(0.4), Inches(0.25), width=Inches(1.0), height=Inches(0.4))
            h1 = s1.shapes.add_textbox(Inches(1.0), Inches(0.9), Inches(11.0), Inches(0.8))
            hr1 = h1.text_frame.paragraphs[0].add_run()
            hr1.text = "Example Archetype Title"
            hr1.font.size = Pt(24)
            b1 = s1.shapes.add_textbox(Inches(1.0), Inches(2.0), Inches(5.8), Inches(4.2))
            br1 = b1.text_frame.paragraphs[0].add_run()
            br1.text = "Bullet placeholder point one"
            br1.font.size = Pt(15)
            s1.shapes.add_picture(str(photo_p), Inches(7.2), Inches(2.0), width=Inches(5.0), height=Inches(3.8))
            ft1 = s1.shapes.add_textbox(Inches(1.0), Inches(6.85), Inches(5.0), Inches(0.4))
            ft1.text_frame.paragraphs[0].text = "Acme Labs Footer 1"

            # Slide 2: Extra unused template slide (must not leak junk after fill)
            s2 = prs.slides.add_slide(blank)
            u2 = s2.shapes.add_textbox(Inches(1.0), Inches(1.5), Inches(8.0), Inches(2.0))
            u2.text_frame.paragraphs[0].text = "Click to add title Lorem ipsum"
            prs.save(str(tpl_p))

            bp = compile_template_blueprint(tpl_p)
            self.assertEqual(bp["template_mode"], "untagged_archetypes")
            self.assertGreaterEqual(bp["protected_count"], 2)
            self.assertGreater(len(bp["slots"]), 3)
            self.assertTrue(any(a["archetype"] == "image_split" for a in bp["slide_archetypes"]))

            # Inject extracted Design DNA into visual_export PNG renderer
            dna_path = render_component_to_png(
                {"type": "bar_chart", "title": "Throughput", "data": {"labels": ["A", "B"], "series": [{"name": "Perf", "values": [12, 24]}]}},
                out_path=vis_p,
                design_dna=bp["design_dna"],
            )
            self.assertTrue(Path(dna_path).is_file())

            # Test overflow continuation splitting cleanly
            over_slides = fit_slides_to_slot_budgets([{"title": "Crowded Slide", "points": [f"Key insight number {i} for verification" for i in range(1, 11)]}])
            self.assertEqual(len(over_slides), 2)
            self.assertIn("(cont.)", over_slides[1]["title"])

            res = self.office.execute({
                "doc_type": "pptx",
                "filename": str(out_p),
                "title": "RISC-V Microarchitecture Review",
                "template_path": str(tpl_p),
                "images": [{"path": str(dna_path), "title": "Throughput"}],
                "slides": [
                    {"title": "Pipeline Stages", "bullets": ["Instruction Fetch and Decode", "ALU Execution", "Memory Writeback"]},
                    {"title": "Hazard Mitigation", "bullets": ["Data forwarding paths", "Branch target prediction", "Load-use stall interlock"]},
                ],
            })
            self.assertTrue(res.success, res.error)
            prs_out = Presentation(str(out_p))
            self.assertEqual(len(prs_out.slides), 3)  # Cover + 2 populated slides (unused example slide dropped!)
            s1_text = " ".join(sh.text_frame.text for sh in prs_out.slides[1].shapes if sh.has_text_frame)
            self.assertIn("Pipeline Stages", s1_text)
            self.assertIn("Acme Labs Footer 1", s1_text)

            # Targeted in-place single-slide revision (update Slide 2 title, bullets & swap picture!)
            res_mod = self.office.execute({
                "doc_type": "pptx",
                "mode": "modify_slide",
                "filename": str(out_p),
                "slide_number": 2,
                "title": "Updated Pipeline Hazards",
                "content": "- Revised forwarding unit logic\n- Zero-cycle branch resolution",
                "images": [{"path": str(swap_p), "title": "Updated Diagram"}],
            })
            self.assertTrue(res_mod.success, res_mod.error)
            prs_mod = Presentation(str(out_p))
            self.assertIn("Updated Pipeline Hazards", " ".join(sh.text_frame.text for sh in prs_mod.slides[1].shapes if sh.has_text_frame))
            # Slide 3 remains untouched!
            self.assertIn("Hazard Mitigation", " ".join(sh.text_frame.text for sh in prs_mod.slides[2].shapes if sh.has_text_frame))
        finally:
            for p in (tpl_p, out_p, logo_p, photo_p, swap_p, vis_p):
                p.unlink(missing_ok=True)

    def test_b_docx_styles_jinja_tags_and_section_edit(self) -> None:
        from docx import Document

        uid = uuid.uuid4().hex[:8]
        tpl_d = cfg_mod.TEMP_DIR / f"doc_tpl_{uid}.docx"
        out_d = cfg_mod.DOCUMENTS_DIR / f"doc_filled_{uid}.docx"
        try:
            d = Document()
            d.sections[0].header.paragraphs[0].text = "CONFIDENTIAL • {{client_name}}"
            d.add_heading("{{project_title}}", level=1)
            # Simulate split XML runs inside {{project_lead}}
            p = d.add_paragraph("Prepared by: ")
            p.add_run("{{project_")
            p.add_run("lead}}")
            tbl = d.add_table(rows=1, cols=2)
            tbl.cell(0, 0).text = "Sponsor"
            tbl.cell(0, 1).text = "{{client_name}}"
            d.add_heading("Technical Overview", level=2)
            d.add_paragraph("Initial baseline engineering notes describing core interfaces and testing goals for approval.")
            d.add_heading("Budget Summary", level=2)
            d.add_paragraph("Unchanged financial milestone schedule across three quarterly delivery phases.")
            d.save(str(tpl_d))

            bp = compile_template_blueprint(tpl_d)
            self.assertEqual(bp["template_mode"], "jinja_tags")
            self.assertIn("project_lead", bp["tags"])

            res = self.office.execute({
                "doc_type": "docx",
                "filename": str(out_d),
                "title": "Edge AI Inference Platform",
                "template_path": str(tpl_d),
                "template_vars": {
                    "project_title": "Edge AI Inference Platform",
                    "project_lead": "Dr. Anita Rao",
                    "client_name": "Meridian Robotics",
                },
                "content": (
                    "## Executive Architecture\n"
                    "This engineering specification details the local inference engine running under tight VRAM limits, "
                    "providing deterministic verification, structured templates, and multi-file synthesis across user workflows."
                ),
            })
            self.assertTrue(res.success, res.error)
            doc_v = Document(str(out_d))
            full_txt = "\n".join(x.text for x in doc_v.paragraphs)
            self.assertIn("Dr. Anita Rao", full_txt)
            self.assertIn("Meridian Robotics", doc_v.tables[0].cell(0, 1).text)
            self.assertIn("Meridian Robotics", doc_v.sections[0].header.paragraphs[0].text)
            self.assertNotIn("{{", full_txt)

            # Targeted section-only update
            mod_res = self.office.execute({
                "doc_type": "docx",
                "mode": "modify_section",
                "filename": str(out_d),
                "section_title": "Budget Summary",
                "content": "Updated fixed-fee engineering allocation approved for Q3 deployment.",
            })
            self.assertTrue(mod_res.success, mod_res.error)
            doc_v2 = Document(str(out_d))
            txt2 = "\n".join(x.text for x in doc_v2.paragraphs)
            self.assertIn("Q3 deployment", txt2)
            self.assertIn("Technical Overview", txt2)
        finally:
            tpl_d.unlink(missing_ok=True)
            out_d.unlink(missing_ok=True)

    def test_c_playwright_studio_pdf_katex_and_stationery(self) -> None:
        import pypdf
        from reportlab.pdfgen import canvas as rl_canvas

        uid = uuid.uuid4().hex[:8]
        out_pdf = cfg_mod.DOCUMENTS_DIR / f"studio_{uid}.pdf"
        stat_pdf = cfg_mod.TEMP_DIR / f"letterhead_{uid}.pdf"
        merged_pdf = cfg_mod.DOCUMENTS_DIR / f"merged_{uid}.pdf"
        chart_p = cfg_mod.TEMP_DIR / f"pdf_chart_{uid}.png"
        chart_p.write_bytes(_png_bytes(900, 500, (47, 93, 70)))

        try:
            res = self.office.execute({
                "doc_type": "pdf",
                "filename": str(out_pdf),
                "title": "Fourier Analysis Study Notes",
                "theme": "academic_lecture",
                "pdf_engine": "studio",
                "images": [{"path": str(chart_p), "caption": "Harmonic Convergence"}],
                "content": (
                    "## Core Transform Identity\n"
                    "The continuous-time Fourier transform maps integrable signals between time and frequency domains via $X(f) = \\int x(t) e^{-j 2\\pi f t} dt$.\n\n"
                    "$$E = \\int_{-\\infty}^{\\infty} |x(t)|^2 dt = \\int_{-\\infty}^{\\infty} |X(f)|^2 df$$\n\n"
                    "| Property | Time Domain | Frequency Domain |\n"
                    "| --- | --- | --- |\n"
                    "| Linearity | $a x(t) + b y(t)$ | $a X(f) + b Y(f)$ |\n"
                    "| Delay | $x(t - t_0)$ | $X(f)e^{-j 2\\pi f t_0}$ |\n\n"
                    "```python\nimport math\ndef sinc(x):\n    return 1.0 if x == 0 else math.sin(math.pi * x) / (math.pi * x)\n```"
                ),
            })
            self.assertTrue(res.success, res.error)
            qa_ok, qa_err = post_render_qa_audit(out_pdf, "pdf")
            self.assertTrue(qa_ok, qa_err)
            r = pypdf.PdfReader(str(out_pdf))
            self.assertGreaterEqual(len(r.pages), 1)
            extracted = " ".join((pg.extract_text() or "") for pg in r.pages)
            self.assertIn("Fourier Analysis Study Notes", extracted)

            # Create single-page letterhead PDF and overlay Studio PDF cleanly onto it
            c = rl_canvas.Canvas(str(stat_pdf))
            c.drawString(50, 760, "ACME UNIVERSITY LETTERHEAD")
            c.save()
            bp_stat = compile_template_blueprint(stat_pdf)
            self.assertEqual(bp_stat["template_mode"], "stationery_letterhead")

            res_stat = self.office.execute({
                "doc_type": "pdf",
                "filename": str(merged_pdf),
                "title": "Official Transcript Letter",
                "template_path": str(stat_pdf),
                "content": (
                    "## Certification Summary\n"
                    "This official memorandum confirms successful completion of all laboratory coursework, engineering verification benchmarks, "
                    "and embedded hardware design reviews across the full academic semester with zero unresolved items."
                ),
            })
            self.assertTrue(res_stat.success, res_stat.error)
            r_m = pypdf.PdfReader(str(merged_pdf))
            txt_m = " ".join((pg.extract_text() or "") for pg in r_m.pages)
            self.assertIn("ACME UNIVERSITY LETTERHEAD", txt_m)
            self.assertIn("Certification Summary", txt_m)
        finally:
            for p in (out_pdf, stat_pdf, merged_pdf, chart_p):
                p.unlink(missing_ok=True)

    def test_d_web_image_quality_gate_and_smart_routing(self) -> None:
        self.assertTrue(is_watermarked_or_blocked_url("https://www.shutterstock.com/image-photo/bridge-123"))
        self.assertTrue(is_watermarked_or_blocked_url("https://media.gettyimages.com/photos/test.jpg"))
        self.assertFalse(is_watermarked_or_blocked_url("https://upload.wikimedia.org/wikipedia/commons/bridge.jpg"))

        self.assertTrue(should_use_vector_diagram("binary search tree insertion diagram"))
        self.assertTrue(should_use_vector_diagram("plot y = sin(x) waveform"))
        self.assertFalse(should_use_vector_diagram("Golden Gate suspension bridge aerial photograph"))

        cands = [
            {"url": "https://www.istockphoto.com/bad_stock.jpg", "title": "Stock", "_raw_bytes": _png_bytes(1200, 800)},
            {"url": "https://upload.wikimedia.org/tiny_thumb.png", "title": "Tiny", "_raw_bytes": _png_bytes(160, 120)},
            {"url": "https://upload.wikimedia.org/portrait_wrong.png", "title": "Portrait", "_raw_bytes": _png_bytes(600, 1100)},
            {"url": "https://upload.wikimedia.org/valid_bridge.png", "title": "Golden Gate Bridge", "attribution": "Wikimedia CC-BY", "_raw_bytes": _png_bytes(1400, 900)},
        ]
        prepared = fetch_web_images("Golden Gate Bridge", count=1, target_width=1000, target_height=600, orientation="landscape", candidate_override=cands)
        try:
            self.assertEqual(len(prepared), 1)
            self.assertEqual(prepared[0]["width"], 1000)
            self.assertEqual(prepared[0]["height"], 600)
            self.assertEqual(prepared[0]["attribution"], "Wikimedia CC-BY") if "attribution" in prepared[0] else self.assertIn("Wikimedia CC-BY", prepared[0]["caption"])
        finally:
            for im in prepared:
                Path(im["path"]).unlink(missing_ok=True)

    def test_e_multi_doc_synthesis_and_template_library_sqlite(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            syl = td_p / "syllabus.txt"
            slides = td_p / "lecture_slides.txt"
            syl.write_text(
                "1. Lexical Analysis and Finite Automata\n"
                "2. Context Free Grammars and LL Parsing\n"
                "3. Intermediate Code Optimization and Register Allocation\n",
                encoding="utf-8",
            )
            slides.write_text(
                "1. Lexical Analysis and Finite Automata\n"
                "2. Context Free Grammars and LL Parsing\n",
                encoding="utf-8",
            )
            bundle = synthesize_multi_document_bundle(
                [{"name": "syllabus.txt", "path": str(syl)}, {"name": "lecture_slides.txt", "path": str(slides)}],
                "create complete study notes covering all syllabus units",
            )
            syn = bundle.get("cross_synthesis") or {}
            self.assertTrue(syn.get("multi_doc"))
            self.assertEqual(syn.get("doc_count"), 2)
            gaps = syn.get("coverage_gaps") or []
            self.assertTrue(any("Register Allocation" in g.get("topic", "") or "Code Optimization" in g.get("topic", "") for g in gaps))
            self.assertIn("[Source: syllabus.txt", bundle["context_text"])

            # SQLite Template Library persistence
            from pptx import Presentation
            tpl_file = td_p / "dept_deck.pptx"
            prs = Presentation()
            prs.slides.add_slide(prs.slide_layouts[0])
            prs.save(str(tpl_file))
            bp = compile_template_blueprint(tpl_file, name="Department Standard")

            tdb = AriaDatabase(td_p / "tpl_test.db")
            tid = tdb.save_template(name=bp["name"], doc_type=bp["doc_type"], file_path=str(tpl_file), blueprint=bp)
            loaded = tdb.get_template_by_name("department standard", doc_type="pptx")
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["id"], tid)
            self.assertGreaterEqual(len(tdb.list_templates("pptx")), 1)
            self.assertTrue(tdb.delete_template(tid))


if __name__ == "__main__":
    unittest.main()

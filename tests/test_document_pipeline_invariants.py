from __future__ import annotations

import hashlib
import io
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image as PILImage

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.orchestrator as orch_mod
import core.orchestrator_pipelines as pipes_mod
import core.verifier as ver_mod
import safety.security as sec_mod
import tools.office_suite as office_mod
from core.doc_formatting import (
    build_validated_document_metadata,
    detect_raw_markup_leaks,
    extract_document_numerics,
    has_dangling_clause_ending,
    has_prompt_leakage,
)
from core.intent import build_task_contract, detect_document_request
from core.orchestrator import Orchestrator, _ExecutionContext
from core.recovery import RecoveryEngine
from core.template_intel import fit_slides_to_slot_budgets, post_render_qa_audit
from core.verifier import VerificationEngine
from memory.database import AriaDatabase
from models.base_client import LLMResponse
from safety.security import Sandbox, SecurityEngine
from tools.content_generator import ContentGeneratorTool
from tools.office_suite import OfficeSuiteTool
from tools.registry import ToolRegistry
from tools.web_images import build_grounded_visual_query, fetch_web_images


def _make_solid_png_bytes(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    img = PILImage.new("RGB", (width, height), color=rgb)
    # Add mild border stripe so perceptual/dimension verification sees crisp non-flat data
    for x in range(0, width, 40):
        img.putpixel((x, height // 2), (255 - rgb[0], 255 - rgb[1], 255 - rgb[2]))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _MultiSpeakerStubInference:
    """Deterministic local stub generating proportional multi-speaker slides with speaker notes."""

    def get_profile_config(self) -> dict:
        return {"model": "qwen3.5:4b", "num_ctx": 4096, "num_predict": 2048, "temperature": 0.2}

    def is_online(self) -> bool:
        return True

    def generate(self, *, prompt: str = "", **_kwargs) -> LLMResponse:
        slide_md = """# Quantum Tunneling

## Slide 1: Agenda & Talk Overview
- Three-part symposium divided into barrier physics, mathematical models, and semiconductor devices.
- Allocated 15 minutes total across three speakers with live Q&A transitions.
Speaker Notes: Welcome everyone to our 15-minute symposium on quantum tunneling. Three speakers will walk sequentially through physical intuition, WKB math, and flash memory applications.

## Slide 2: Speaker 1 — Classical vs Quantum Barriers
- Classical particles reflect completely whenever kinetic energy lies below barrier height.
- Quantum wavefunctions penetrate classically forbidden regions with exponential decay inside the barrier.
> Key Takeaway: Wave nature converts an impossible jump into a finite transmission probability.
Speaker Notes: Speaker 1 opens by contrasting classical marble collisions against quantum wave amplitude decaying smoothly inside a potential wall.

## Slide 3: Speaker 1 — Exponential Attenuation Length
- Decay constant depends inversely on reduced Planck constant and directly on square root of mass times barrier deficit.
- Electron tunneling dominates over proton tunneling because smaller mass produces much longer penetration tails.
Speaker Notes: Speaker 1 emphasizes why mass sensitivity explains why electron tunneling governs electronics while alpha decay spans orders of magnitude in half-life.

## Slide 4: Speaker 2 — Wavefunction Matching & WKB Approximation
- Continuity of wavefunction amplitude and spatial derivative connects incoming, evanescent, and transmitted waves.
- Transmission coefficient obeys $T \\approx \\exp(-2\\kappa d)$ across smooth rectangular barriers.
$$T = \\frac{1}{1 + \\frac{V_0^2 \\sinh^2(\\kappa d)}{4E(V_0 - E)}}$$
Speaker Notes: Speaker 2 derives the exact matching conditions across both barrier boundaries and explains how wide or tall barriers suppress transmission exponentially.

## Slide 5: Speaker 2 — Resonant Tunneling Conditions
- Double-barrier quantum wells trap discrete quasi-bound energy states inside thin central layers.
- Aligned incident energies boost transmission near unity, producing negative differential resistance curves.
Speaker Notes: Speaker 2 shows how constructive interference inside a resonant well overcomes two consecutive barriers at tuned bias voltages.

## Slide 6: Speaker 3 — Scanning Tunneling Microscopy
- Piezoelectric metal tip hovers one nanometer above conducting surfaces while holding small bias voltage.
- Sub-angstrom vertical shifts alter tunneling current tenfold, resolving single atoms non-destructively.
Speaker Notes: Speaker 3 demonstrates how exponential sensitivity turns tunneling current into a sub-atomic topographic probe.

## Slide 7: Speaker 3 — Flash Memory & Fusion Applications
- Floating-gate transistors trap electrons across thin oxide insulation via Fowler-Nordheim tunneling.
- Solar proton-proton fusion relies on nuclear tunneling far below classical Coulomb repulsion temperatures.
Speaker Notes: Speaker 3 connects solid-state SSD storage directly to stellar nucleosynthesis through the exact same quantum tunneling physics.

## Slide 8: Summary & Key Formulas
- Tunneling arises directly from wave continuity across thin finite barriers.
- Exponential dependence enables nanoscale imaging, non-volatile memory, and stellar fusion.
Speaker Notes: In closing, all three speakers recap how barrier width d and height deficit govern applications from flash memory to stars.
"""
        return LLMResponse(
            text=slide_md,
            model="qwen3.5:4b",
            tokens_used=220,
            prompt_tokens=90,
            completion_tokens=130,
            eval_ms=42,
            tokens_per_sec=110.0,
        )

    def chat(self, messages=None, **_kwargs) -> LLMResponse:
        return self.generate()


class TestDocumentPipelineInvariants(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.tmp_desktop = self.root / "Desktop"
        self.tmp_docs = self.root / "Documents"
        self.tmp_ws = self.root / "Workspace"
        self.tmp_rollback = self.root / "rollback"
        for d in (self.tmp_desktop, self.tmp_docs, self.tmp_ws, self.tmp_rollback):
            d.mkdir(parents=True, exist_ok=True)
        self.sandbox = Sandbox()
        self.sandbox.add_allowed_path(self.root)
        self.sandbox.add_allowed_path(self.tmp_desktop)
        self.sandbox.add_allowed_path(self.tmp_docs)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_1_universal_metadata_numeric_binding_and_speaker_scaling(self) -> None:
        prompts = [
            {
                "cmd": "Prepare a PowerPoint presentation on quantum tunneling for 3 speakers totaling 15 minutes for undergrad students and save it cleanly to my Desktop",
                "doc_type": "pptx",
                "style": "presentation",
                "expect_title_sub": "Quantum Tunneling",
                "expect_slides": None,
                "expect_speakers": 3,
                "expect_mins": 15,
                "expect_examples": None,
                "expect_dir": "Desktop",
                "forbidden": ("speakers", "15", "minutes", "students", "undergrad", "desktop", "cleanly", "prepare"),
            },
            {
                "cmd": "Build an AI supply chain logistics pitch deck lasting 10 minutes with 2 real-world examples for executive stakeholders, export into Documents",
                "doc_type": "pptx",
                "style": "presentation",
                "expect_title_sub": "Supply Chain Logistics",
                "expect_slides": None,
                "expect_speakers": None,
                "expect_mins": 10,
                "expect_examples": 2,
                "expect_dir": "Documents",
                "forbidden": ("lasting", "minutes", "examples", "executive", "stakeholders", "documents", "export"),
            },
            {
                "cmd": "Create an 8-slide presentation about the Industrial Revolution with speaker notes for high-school learners",
                "doc_type": "pptx",
                "style": "presentation",
                "expect_title_sub": "Industrial Revolution",
                "expect_slides": 8,
                "expect_speakers": None,
                "expect_mins": None,
                "expect_examples": None,
                "expect_dir": "",
                "forbidden": ("8-slide", "learners", "high-school", "speaker", "create"),
            },
            {
                "cmd": "hey aria please write a messy informal report on battery thermal runaway including 4 case studies and formulas and put it on desktop",
                "doc_type": "docx",
                "style": "report",
                "expect_title_sub": "Battery Thermal Runaway",
                "expect_slides": None,
                "expect_speakers": None,
                "expect_mins": None,
                "expect_examples": 4,
                "expect_dir": "Desktop",
                "forbidden": ("hey", "aria", "messy", "informal", "desktop", "studies", "please"),
            },
        ]

        for case in prompts:
            nums = extract_document_numerics(case["cmd"])
            self.assertEqual(nums["slide_count"], case["expect_slides"], case["cmd"])
            self.assertEqual(nums["speaker_count"], case["expect_speakers"], case["cmd"])
            self.assertEqual(nums["duration_minutes"], case["expect_mins"], case["cmd"])
            self.assertEqual(nums["example_count"], case["expect_examples"], case["cmd"])

            spec = detect_document_request(case["cmd"])
            self.assertIsNotNone(spec, case["cmd"])
            assert spec is not None
            self.assertEqual(spec.doc_type, case["doc_type"])
            self.assertEqual(spec.save_dir, case["expect_dir"])

            meta = build_validated_document_metadata(
                case["cmd"],
                doc_type=spec.doc_type,
                style=spec.style,
                explicit_title=spec.clean_title or spec.topic,
                save_dir=spec.save_dir,
            )
            self.assertLessEqual(len(meta.short_header), 45)
            self.assertNotIn("\n", meta.short_header)
            self.assertLessEqual(len(meta.filename_stem), 48)
            self.assertFalse(has_prompt_leakage(meta.clean_title)[0], meta.clean_title)
            self.assertIn(case["expect_title_sub"].lower(), meta.clean_title.lower())
            for bad_tok in case["forbidden"]:
                self.assertNotIn(bad_tok, meta.clean_title.lower(), (case["cmd"], meta.clean_title))
                self.assertNotIn(bad_tok, meta.filename_stem.lower(), (case["cmd"], meta.filename_stem))

            contract = build_task_contract(case["cmd"])
            self.assertIsNotNone(contract)

        # End-to-end multi-speaker PPTX pipeline execution confirming Agenda + Speaker sections + Speaker Notes
        test_db = AriaDatabase(self.root / "aria_test.db")
        tools = ToolRegistry()
        stub_inf = _MultiSpeakerStubInference()
        tools.register("content_generator", ContentGeneratorTool(stub_inf))
        tools.register("office_suite", OfficeSuiteTool(self.sandbox))
        sec = SecurityEngine(sandbox=self.sandbox)
        orch = Orchestrator(tools=tools, inference_manager=stub_inf, security=sec)

        spec_ms = detect_document_request(prompts[0]["cmd"])
        assert spec_ms is not None
        ctx = _ExecutionContext(
            task_id="t_ms_01",
            conversation_id="c_ms_01",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
            contract=build_task_contract(prompts[0]["cmd"]),
        )
        rec = RecoveryEngine(stub_inf)
        events: list[dict] = []

        with (
            patch.object(orch_mod, "db", test_db),
            patch.object(ver_mod, "db", test_db),
            patch.object(sec_mod, "db", test_db),
            patch("core.orchestrator_pipelines.DESKTOP_DIR", self.tmp_desktop),
            patch("core.orchestrator_pipelines.DOCUMENTS_DIR", self.tmp_docs),
            patch("safety.security.DESKTOP_DIR", self.tmp_desktop),
            patch("safety.security.DOCUMENTS_DIR", self.tmp_docs),
            patch("tools.office_suite.DOCUMENTS_DIR", self.tmp_docs),
            patch("safety.rollback.ROLLBACK_DIR", self.tmp_rollback),
            patch("tools.web_images.fetch_web_images", return_value=[]),
        ):
            res = orch._execute_direct_document_pipeline(
                prompts[0]["cmd"],
                spec_ms,
                ctx,
                "",
                rec,
                events.append,
            )

        self.assertTrue(res.success, f"Multi-speaker pipeline failed: {res.error}")
        desk_ppts = list(self.tmp_desktop.glob("*.pptx"))
        self.assertEqual(len(desk_ppts), 1, f"Expected 1 clean PPTX in Desktop, got {desk_ppts}")
        out_ppt = desk_ppts[0]
        self.assertLessEqual(len(out_ppt.stem), 48)
        self.assertFalse(has_prompt_leakage(out_ppt.stem.replace("_", " "))[0], out_ppt.stem)

        from pptx import Presentation
        prs = Presentation(str(out_ppt))
        # Must scale proportionally for 3 speakers (NOT misbound as 3 slides!)
        self.assertGreaterEqual(len(prs.slides), 8)
        for slide_idx, slide in enumerate(prs.slides, 1):
            self.assertTrue(slide.has_notes_slide, f"Slide {slide_idx} missing notes_slide")
            note_txt = slide.notes_slide.notes_text_frame.text.strip()
            self.assertGreaterEqual(len(note_txt.split()), 6, f"Slide {slide_idx} Speaker Notes empty/short: {note_txt!r}")

    def test_2_zero_raw_latex_or_markdown_in_pptx_and_docx(self) -> None:
        office = OfficeSuiteTool(self.sandbox)

        rich_slide_md = """# Quantitative Finance & Wave Optics

## Slide 1: Hamiltonian Spectrum
- The harmonic oscillator obeys **discrete quantization** across levels with *zero-point offset*.
- Matrix element evaluation uses $\\langle \\psi | \\hat{H} | \\psi \\rangle$ and `eigen_solver()` routines.
- Wavelength shift follows $\\lambda_n = \\alpha_0 + \\beta_1 x^2$ across cavity modes.
$$E_n = \\left(n + \\frac{1}{2}\\right)\\hbar\\omega$$
> Key Takeaway: Ground-state energy remains strictly positive even at zero temperature.
Speaker Notes: Walk through discrete eigenvalues and zero-point fluctuation carefully.

## Slide 2: Portfolio Variance & Free Energy
- Portfolio risk obeys $\\sigma_p = \\sqrt{w_1^2 \\sigma_1^2 + 2w_1 w_2 \\rho_{12} \\sigma_1 \\sigma_2}$ across assets.
- Chemical potential sums over components via $\\Delta G = \\sum_{i=1}^N \\mu_i n_i$ at equilibrium.
- Analytic identity \\(e^{i\\pi} + 1 = 0\\) links Euler phases cleanly.
$$\\sigma_p = \\sqrt{w_1^2 \\sigma_1^2 + w_2^2 \\sigma_2^2 + 2 w_1 w_2 \\rho_{12} \\sigma_1 \\sigma_2}$$
Speaker Notes: Connect stochastic covariance terms directly to variance reduction.
"""
        ppt_res = office.execute({
            "doc_type": "pptx",
            "filename": str(self.tmp_docs / "Finance_Wave_Optics.pptx"),
            "title": "Quantitative Finance & Wave Optics",
            "content": rich_slide_md,
        })
        self.assertTrue(ppt_res.success, ppt_res.error)
        ppt_path = Path(ppt_res.data["file_path"])

        from pptx import Presentation
        prs = Presentation(str(ppt_path))
        saw_bold_run = False
        saw_sub_or_super = False
        for slide in prs.slides:
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for p in shape.text_frame.paragraphs:
                        leaks = detect_raw_markup_leaks(p.text)
                        self.assertEqual(leaks, [], f"Raw markup leaked into PPTX paragraph: {p.text!r} -> {leaks}")
                        self.assertNotIn("• >", p.text)
                        for r in p.runs:
                            if r.font.bold:
                                saw_bold_run = True
                            baseline = r.font._element.attrib.get("baseline")
                            if baseline in ("30000", "-25000"):
                                saw_sub_or_super = True
        self.assertTrue(saw_bold_run, "Expected native PPTX bold runs from **markdown**")
        self.assertTrue(saw_sub_or_super, "Expected native PPTX subscript/superscript XML baseline attributes")
        qa_ppt_ok, qa_ppt_issues = post_render_qa_audit(ppt_path, "pptx")
        self.assertTrue(qa_ppt_ok, f"PPTX QA failed: {qa_ppt_issues}")

        rich_docx_md = """# Quantitative Finance & Wave Optics

## Energy Quantization & Eigenstates
The harmonic oscillator exhibits **discrete quantization** and *strictly positive* ground-state energy using `eigen_solver()`. Evaluation of $\\langle \\psi | \\hat{H} | \\psi \\rangle$ yields real observables and $\\lambda_n = \\alpha_0 + \\beta_1 x^2$ across cavity resonances.

$$E_n = \\left(n + \\frac{1}{2}\\right)\\hbar\\omega$$

> Key Takeaway: Zero-point energy persists even at absolute zero temperature.

## Covariance & Thermodynamic Free Energy
Multi-asset portfolio risk depends on $\\sigma_p = \\sqrt{w_1^2 \\sigma_1^2 + w_2^2 \\sigma_2^2}$ while chemical equilibrium minimizes $\\Delta G = \\sum_{i=1}^N \\mu_i n_i$ and obeys \\(e^{i\\pi} + 1 = 0\\).

$$\\Delta G = \\int_{T_1}^{T_2} C_p\\,\\mathrm{d}T$$
"""
        doc_res = office.execute({
            "doc_type": "docx",
            "filename": str(self.tmp_docs / "Finance_Wave_Optics.docx"),
            "title": "Quantitative Finance & Wave Optics",
            "content": rich_docx_md,
        })
        self.assertTrue(doc_res.success, doc_res.error)
        docx_path = Path(doc_res.data["file_path"])

        import docx as py_docx
        doc = py_docx.Document(str(docx_path))
        saw_docx_bold = False
        saw_docx_sub_super = False
        for p in doc.paragraphs:
            leaks = detect_raw_markup_leaks(p.text)
            self.assertEqual(leaks, [], f"Raw markup leaked into DOCX paragraph: {p.text!r} -> {leaks}")
            for r in p.runs:
                if r.bold:
                    saw_docx_bold = True
                if r.font.superscript or r.font.subscript:
                    saw_docx_sub_super = True
        self.assertTrue(saw_docx_bold, "Expected native DOCX bold runs from **markdown**")
        self.assertTrue(saw_docx_sub_super, "Expected native DOCX sub/superscript runs from inline math")
        qa_docx_ok, qa_docx_issues = post_render_qa_audit(docx_path, "docx")
        self.assertTrue(qa_docx_ok, f"DOCX QA failed: {qa_docx_issues}")

    def test_3_measured_box_fit_and_zero_mid_sentence_truncation(self) -> None:
        long_bullets = [
            "Steam turbines convert pressurized thermal energy into rotational mechanical work with high thermal efficiency.",
            "Superheated vapor expands sequentially through stationary stator nozzles and high-strength rotating rotor blades.",
            "Multi-stage extraction ports bleed intermediate steam to preheat boiler feedwater cleanly across thermodynamic cycles.",
            "Surface condensers reject latent heat into external cooling water circuits to maintain deep exhaust vacuum pressures.",
            "Regenerative Rankine architectures boost overall plant Carnot efficiency while lowering specific fuel consumption per megawatt.",
            "Digital electro-hydraulic governors continuously regulate inlet throttle valves to stabilize grid frequency during load swings.",
            "Corrosion-resistant titanium condenser tubing extends offshore power plant operational intervals beyond thirty years.",
            "Waste-heat recovery boilers capture turbine exhaust enthalpy for industrial district heating and desalination complexes.",
            "Predictive vibration diagnostics monitor rotor bearing clearances before cavitation or blade fatigue develops in service.",
        ]

        # (a) Rigid exact_slide_limit=3 (1 Cover + 2 content slides) must condense strictly at sentence boundaries & preserve speaker notes
        capped = fit_slides_to_slot_budgets(
            [
                {"slide_id": "s_therm", "title": "Rankine Steam Cycle", "points": list(long_bullets), "notes": ""},
                {"slide_id": "s_cond", "title": "Condenser Heat Rejection", "points": list(long_bullets[:4]), "notes": ""},
            ],
            exact_slide_limit=3,
        )
        self.assertEqual(len(capped), 2)
        for sl in capped:
            for pt in sl["points"]:
                bad_d, d_reason = has_dangling_clause_ending(pt)
                self.assertFalse(bad_d, f"Truncated mid-sentence under rigid limit: {pt!r} ({d_reason})")
        self.assertTrue(capped[0].get("overflow_notes"), "Expected overflow bullets moved into overflow_notes under rigid cap")

        # (b) Flexible OfficeSuiteTool build splits densely packed slide into clean continuation slides without overlap
        office = OfficeSuiteTool(self.sandbox)
        dense_res = office.execute({
            "doc_type": "pptx",
            "filename": str(self.tmp_docs / "Steam_Cycle_Engineering.pptx"),
            "title": "Steam Turbine Thermodynamics",
            "slides": [
                {"slide_id": "s_1", "title": "Rankine Steam Cycle Architecture", "points": list(long_bullets), "speaker_notes": "Explain full steam path."},
            ],
        })
        self.assertTrue(dense_res.success, dense_res.error)
        dense_path = Path(dense_res.data["file_path"])

        from pptx import Presentation
        prs = Presentation(str(dense_path))
        # Cover + split continuation slides (>= 3 slides total)
        self.assertGreaterEqual(len(prs.slides), 3)
        slide_titles = []
        for s in prs.slides:
            for sh in s.shapes:
                if sh.has_text_frame:
                    for p in sh.text_frame.paragraphs:
                        txt = p.text.strip()
                        if txt.startswith("• "):
                            clean_b = txt[2:].strip()
                            bad_b, b_reason = has_dangling_clause_ending(clean_b)
                            self.assertFalse(bad_b, f"Dangling bullet found in PPTX: {clean_b!r} ({b_reason})")
                    if sh.text_frame.paragraphs:
                        slide_titles.append(sh.text_frame.paragraphs[0].text.strip())
        self.assertTrue(any("(cont.)" in t for t in slide_titles), f"Expected continuation slide in {slide_titles}")
        qa_ok, qa_issues = post_render_qa_audit(dense_path, "pptx")
        self.assertTrue(qa_ok, f"Dense fitted PPTX failed QA: {qa_issues}")

    def test_4_record_bound_visuals_and_concept_grounded_queries(self) -> None:
        # Prepare two visually distinguishable PNGs (Crimson-gold vs Deep-blue)
        img_solar_p = self.root / "solar_crimson.png"
        img_grid_p = self.root / "grid_blue.png"
        img_solar_p.write_bytes(_make_solid_png_bytes(1200, 780, (210, 45, 35)))
        img_grid_p.write_bytes(_make_solid_png_bytes(1200, 780, (25, 75, 215)))

        def _dominant_channel(blob: bytes) -> str:
            with PILImage.open(io.BytesIO(blob)) as im:
                rgb = im.convert("RGB")
                r, g, b = rgb.getpixel((rgb.width // 2 + 5, rgb.height // 2))
                return "red" if r > b + 40 else ("blue" if b > r + 40 else "other")

        office = OfficeSuiteTool(self.sandbox)
        long_solar_pts = [
            f"Photovoltaic junction separation point {i} converts incident solar photons cleanly into DC current with zero moving wear parts."
            for i in range(1, 9)
        ]
        res = office.execute({
            "doc_type": "pptx",
            "filename": str(self.tmp_docs / "Solar_Grid_Visuals.pptx"),
            "title": "Solar Energy & Grid Storage",
            "slides": [
                {"slide_id": "s_agenda", "title": "Agenda", "points": ["Review photovoltaic physics.", "Inspect utility battery inverters."]},
                {"slide_id": "s_solar", "title": "Photovoltaic Capture", "points": long_solar_pts},
                {"slide_id": "s_grid", "title": "Utility Battery Storage", "points": ["Lithium-iron-phosphate racks stabilize evening peak demand.", "Bidirectional inverters synchronize grid phase frequency."]},
            ],
            "images": [
                {"path": str(img_solar_p), "slide_id": "s_solar", "title": "Solar Photovoltaic Array"},
                {"path": str(img_grid_p), "slide_id": "s_grid", "title": "Utility Battery Bank"},
            ],
        })
        self.assertTrue(res.success, res.error)
        out_pptx = Path(res.data["file_path"])

        from pptx import Presentation
        prs = Presentation(str(out_pptx))
        # Slide order expected: Cover, Agenda, Photovoltaic Capture (+ img_solar), Photovoltaic Capture (cont.) (no grid image!), Utility Battery Storage (+ img_grid)
        slide_img_channels: list[tuple[str, list[str]]] = []
        for s in prs.slides:
            title_txt = ""
            for sh in s.shapes:
                if sh.has_text_frame and len(sh.text_frame.text.strip()) > 2 and " / " not in sh.text_frame.text[:15]:
                    title_txt = sh.text_frame.text.splitlines()[0].strip()
                    break
            chans = [_dominant_channel(sh.image.blob) for sh in s.shapes if sh.shape_type == 13]  # PICTURE == 13
            slide_img_channels.append((title_txt, chans))

        agenda_chans = [ch for t, ch in slide_img_channels if "Agenda" in t]
        self.assertTrue(agenda_chans and agenda_chans[0] == [], f"Agenda stole a content image: {slide_img_channels}")

        solar_main = [ch for t, ch in slide_img_channels if "Photovoltaic Capture" in t and "(cont.)" not in t]
        self.assertEqual(solar_main, [["red"]], f"Solar image shifted off Photovoltaic Capture: {slide_img_channels}")

        grid_main = [ch for t, ch in slide_img_channels if "Utility Battery Storage" in t]
        self.assertEqual(grid_main, [["blue"]], f"Grid image shifted off Utility Battery Storage: {slide_img_channels}")

        # Verify poetic titles do NOT hijack search query away from domain subject
        vkind, vquery = build_grounded_visual_query(
            "Photosynthesis Light Reactions",
            slide_title="The Emerald Engine Awakens",
            bullets=["Chlorophyll molecules absorb red and blue photons inside thylakoid membranes"],
        )
        self.assertIn("photosynthesis", vquery.lower())
        self.assertNotIn("awakens", vquery.lower())

        # Verify fetch_web_images rejects clipart / slideshare / slide screenshots while accepting clean Wikimedia photo
        good_jpg = _make_solid_png_bytes(1280, 780, (30, 140, 80))
        filtered = fetch_web_images(
            "chloroplast thylakoid photosynthesis diagram",
            count=1,
            core_subject="Photosynthesis Light Reactions",
            candidate_override=[
                {
                    "url": "https://www.slideshare.net/user/photosynthesis-ppt-slide-3.jpg",
                    "title": "Photosynthesis Lecture Slide 3 PowerPoint",
                    "source": "slideshare.net",
                    "_raw_bytes": good_jpg,
                },
                {
                    "url": "https://pinterest.com/pin/12345_clipart.png",
                    "title": "Cute clipart cartoon plant vector",
                    "source": "pinterest.com",
                    "_raw_bytes": good_jpg,
                },
                {
                    "url": "https://commons.wikimedia.org/wiki/File:Chloroplast_diagram.png",
                    "title": "Photosynthesis chloroplast light reaction thylakoid membrane",
                    "source": "Wikimedia Commons",
                    "license": "CC-BY-SA",
                    "_raw_bytes": good_jpg,
                },
            ],
        )
        self.assertEqual(len(filtered), 1)
        self.assertIn("Wikimedia", filtered[0]["source"])

    def test_5_fail_closed_on_disk_qa_and_verifier_gate(self) -> None:
        from pptx import Presentation
        from pptx.util import Inches, Pt
        import docx as py_docx

        verifier = VerificationEngine()

        def _make_pptx_with(name: str, *, header: str = "Clean Topic", bullet: str = "Complete thermodynamic explanation of laser cavities.") -> Path:
            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            hb = slide.shapes.add_textbox(Inches(0.75), Inches(0.25), Inches(11.8), Inches(0.32))
            hb.text_frame.text = f"01 / 01  •  {header}"
            tb = slide.shapes.add_textbox(Inches(0.75), Inches(0.75), Inches(11.8), Inches(0.8))
            tb.text_frame.text = "Laser Physics Fundamentals"
            bb = slide.shapes.add_textbox(Inches(0.75), Inches(1.75), Inches(11.8), Inches(4.5))
            bb.text_frame.word_wrap = True
            p1 = bb.text_frame.paragraphs[0]
            p1.text = f"•  {bullet}"
            p1.font.size = Pt(14)
            p2 = bb.text_frame.add_paragraph()
            p2.text = "•  Population inversion achieves net optical amplification inside resonant mirror cavities."
            p2.font.size = Pt(14)
            out = self.tmp_docs / name
            prs.save(str(out))
            return out

        # Defect A: Raw LaTeX inside PPTX XML
        bad_latex = _make_pptx_with("bad_latex.pptx", bullet=r"Energy ratio obeys $$\frac{a}{b}$$ and \langle \psi | \psi \rangle cleanly.")
        ok_a, issues_a = post_render_qa_audit(bad_latex, "pptx")
        self.assertFalse(ok_a)
        self.assertFalse(verifier._verify_file_on_disk(bad_latex, "make a presentation on lasers", {})["passed"])

        # Defect B: Prompt leakage in running header (>45 chars / instructional meta)
        bad_hdr = _make_pptx_with("bad_hdr.pptx", header="Make me a presentation on lasers for 3 speakers and save to Desktop")
        ok_b, issues_b = post_render_qa_audit(bad_hdr, "pptx")
        self.assertFalse(ok_b)
        self.assertFalse(verifier._verify_file_on_disk(bad_hdr, "make a presentation on lasers", {})["passed"])

        # Defect C: Dangling mid-sentence truncation
        bad_trunc = _make_pptx_with("bad_trunc.pptx", bullet="Stimulated emission occurs when incoming photons interact cleanly with the")
        ok_c, issues_c = post_render_qa_audit(bad_trunc, "pptx")
        self.assertFalse(ok_c)
        self.assertFalse(verifier._verify_file_on_disk(bad_trunc, "make a presentation on lasers", {})["passed"])

        # Defect D: Massive textbox overflowing bottom slide margin
        prs_ov = Presentation()
        prs_ov.slide_width = Inches(13.333)
        prs_ov.slide_height = Inches(7.5)
        sl_ov = prs_ov.slides.add_slide(prs_ov.slide_layouts[6])
        ov_box = sl_ov.shapes.add_textbox(Inches(0.75), Inches(5.8), Inches(5.0), Inches(1.2))
        ov_box.text_frame.word_wrap = True
        for i in range(18):
            p = ov_box.text_frame.paragraphs[0] if i == 0 else ov_box.text_frame.add_paragraph()
            p.text = f"Overflow diagnostic line {i + 1} containing substantive physics content spanning multiple lines."
            p.font.size = Pt(18)
        bad_ov = self.tmp_docs / "bad_overflow.pptx"
        prs_ov.save(str(bad_ov))
        ok_d, issues_d = post_render_qa_audit(bad_ov, "pptx")
        self.assertFalse(ok_d)
        self.assertFalse(verifier._verify_file_on_disk(bad_ov, "make a presentation on lasers", {})["passed"])

        # Defect E: Raw Markdown / LaTeX in DOCX
        bad_doc = py_docx.Document()
        bad_doc.add_heading("Thermal Conduction", level=1)
        bad_doc.add_paragraph("Heat flux uses **Fourier conduction** with root formula \\sqrt{k} across slabs and extra explanatory words for length verification.")
        bad_doc_p = self.tmp_docs / "bad_markup.docx"
        bad_doc.save(str(bad_doc_p))
        ok_e, issues_e = post_render_qa_audit(bad_doc_p, "docx")
        self.assertFalse(ok_e)
        self.assertFalse(verifier._verify_file_on_disk(bad_doc_p, "write notes on thermal conduction", {})["passed"])

        # Clean multi-speaker deck passes when command says "for 3 speakers totaling 15 minutes" and deck has 7 clean slides
        prs_ok = Presentation()
        prs_ok.slide_width = Inches(13.333)
        prs_ok.slide_height = Inches(7.5)
        for s_i in range(7):
            s = prs_ok.slides.add_slide(prs_ok.slide_layouts[6])
            hb = s.shapes.add_textbox(Inches(0.75), Inches(0.25), Inches(11.8), Inches(0.32))
            hb.text_frame.text = f"{s_i + 1:02d} / 07  •  Laser Optics"
            tb = s.shapes.add_textbox(Inches(0.75), Inches(0.75), Inches(11.8), Inches(0.75))
            tb.text_frame.text = f"Laser Cavity Mode {s_i + 1}"
            bb = s.shapes.add_textbox(Inches(0.75), Inches(1.75), Inches(11.8), Inches(3.8))
            bb.text_frame.word_wrap = True
            p = bb.text_frame.paragraphs[0]
            p.text = f"•  Optical gain section {s_i + 1} produces coherent monochromatic radiation via stimulated emission."
            p.font.size = Pt(14)
        clean_p = self.tmp_docs / "Laser_Optics_Presentation.pptx"
        prs_ok.save(str(clean_p))
        ok_res = verifier._verify_file_on_disk(
            clean_p,
            "Prepare a PowerPoint presentation on laser optics for 3 speakers totaling 15 minutes",
            {},
        )
        self.assertTrue(ok_res["passed"], f"Clean multi-speaker deck rejected falsely: {ok_res}")


if __name__ == "__main__":
    unittest.main()

"""Regression tests for PPTX output creation failures (logger.debug, callout box overflow, and ppt topic extraction)."""
from __future__ import annotations

import io
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image as PILImage

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.orchestrator as orch_mod
import core.verifier as ver_mod
import safety.security as sec_mod
from core.doc_formatting import build_validated_document_metadata, has_prompt_leakage
from core.intent import build_task_contract, detect_document_request
from core.orchestrator import Orchestrator, _ExecutionContext
from core.recovery import RecoveryEngine
from core.template_intel import post_render_qa_audit
from memory.database import AriaDatabase
from memory.logger import AriaLogger, logger
from models.base_client import LLMResponse
from safety.security import Sandbox, SecurityEngine
from tools.content_generator import ContentGeneratorTool
from tools.office_suite import OfficeSuiteTool
from tools.registry import ToolRegistry
from tools.web_images import fetch_web_images


def _png_bytes(w: int = 1200, h: int = 780) -> bytes:
    buf = io.BytesIO()
    PILImage.new("RGB", (w, h), (40, 110, 75)).save(buf, format="PNG")
    return buf.getvalue()


class _RenewableEnergyStubInference:
    """Deterministic stub mimicking 6-speaker presentation output with multi-line callouts."""

    def get_profile_config(self) -> dict:
        return {"model": "qwen3.5:4b", "num_ctx": 4096, "num_predict": 2048, "temperature": 0.2}

    def is_online(self) -> bool:
        return True

    def generate(self, *, prompt: str = "", **_kwargs) -> LLMResponse:
        # Verify the prompt actually received the clean energy topic, never 'Ppt Each Having Sufficient...'
        assert "renewable" in prompt.lower(), f"Prompt lost actual topic: {prompt[:260]}"
        md = """# Renewable vs Non-Renewable Energy

## Agenda & Presenter Roadmap
- Overview of global energy classification and primary resource availability across six speakers.
- Comparative analysis covering generation physics, lifecycle emissions, grid reliability, and economics.
> Speaker Allocation: Six speakers cover solar, wind, hydro, fossil fuels, nuclear energy, and grid transition strategy across dedicated sections.
Speaker Notes: Welcome everyone to our six-speaker presentation comparing renewable and non-renewable energy sources.

## Speaker 1: Solar & Wind Fundamentals
- Photovoltaic panels convert sunlight directly into electricity using semiconductor p-n junctions.
- Wind turbines capture kinetic airflow across aerodynamic blades driving synchronous generators.
> Practical Insight: Utility-scale solar and onshore wind now deliver the lowest levelized cost of electricity in most regions worldwide while reducing operating fuel exposure.
Speaker Notes: Speaker 1 introduces solar photovoltaic and wind kinetic energy conversion fundamentals.

## Speaker 2: Hydropower & Geothermal Systems
- Hydroelectric dams convert gravitational potential energy of stored water into stable baseload power.
- Geothermal plants tap deep crustal thermal reservoirs for continuous dispatchable electricity.
> Grid Advantage: Unlike variable weather-dependent generation, reservoir hydropower and geothermal stations supply steady synchronous inertia and rapid ramping capability around the clock.
Speaker Notes: Speaker 2 explains dispatchable renewable resources including hydro and geothermal plants.

## Speaker 3: Coal, Oil, and Natural Gas
- Fossil fuels release stored chemical energy through high-temperature combustion driving steam or gas turbines.
- High energy density and existing pipeline infrastructure support on-demand industrial heat and transport.
> Carbon Tradeoff: While fossil fuels offer mature dispatchability and transport portability, combustion emits greenhouse gases, sulfur oxides, and particulate pollution requiring mitigation.
Speaker Notes: Speaker 3 examines fossil energy density alongside environmental and emissions tradeoffs.

## Speaker 4: Nuclear Fission & Waste Management
- Controlled uranium fission heats pressurized coolant loops without direct stack carbon dioxide emissions.
- Long-lived spent fuel requires shielded dry-cask storage and deep geological repository planning.
> Reliability Note: Nuclear reactors operate above ninety percent capacity factors continuously, bridging seasonal renewable gaps while demanding rigorous safety and waste stewardship.
Speaker Notes: Speaker 4 discusses nuclear power capacity factors, safety systems, and spent fuel management.

## Speaker 5: Grid Storage & Intermittency Solutions
- Lithium-iron-phosphate batteries and pumped hydro balance multi-hour diurnal renewable swings.
- High-voltage direct current transmission links geographically diverse wind and solar corridors cleanly.
> Systems Engineering: Integrating high shares of variable renewables requires coordinated storage, smart inverters, demand response, and long-distance grid interconnections across regions.
Speaker Notes: Speaker 5 details utility storage technologies and transmission modernization.

## Speaker 6: Economic Transition & Key Takeaways
- Capital expenditure dominates renewable costs whereas ongoing fuel purchases dominate fossil plant budgets.
- Hybrid portfolios pair low-cost clean generation with firm low-carbon capacity for resilient decarbonization.
> Closing Synthesis: Balancing energy security, affordability, and climate goals demands combining rapid renewable expansion with modern storage, grid upgrades, and targeted clean firm power for sustainable industrial growth over the coming decades.
Speaker Notes: Speaker 6 concludes with lifecycle economics and balanced policy takeaways.
"""
        return LLMResponse(
            text=md,
            model="qwen3.5:4b",
            tokens_used=350,
            prompt_tokens=110,
            completion_tokens=240,
            eval_ms=65,
            tokens_per_sec=90.0,
        )

    def chat(self, messages=None, **_kwargs) -> LLMResponse:
        return self.generate()


class TestPptxOutputRegressions(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.tmp_desktop = self.root / "Desktop"
        self.tmp_docs = self.root / "Documents"
        self.tmp_rollback = self.root / "rollback"
        for d in (self.tmp_desktop, self.tmp_docs, self.tmp_rollback):
            d.mkdir(parents=True, exist_ok=True)
        self.sandbox = Sandbox()
        self.sandbox.add_allowed_path(self.root)
        self.sandbox.add_allowed_path(self.tmp_desktop)
        self.sandbox.add_allowed_path(self.tmp_docs)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_1_logger_supports_debug_and_warn_and_web_image_errors_never_crash(self) -> None:
        self.assertTrue(hasattr(logger, "debug"), "AriaLogger missing .debug() method")
        self.assertTrue(hasattr(logger, "warn"), "AriaLogger missing .warn() method")
        logger.debug("Diagnostic debug message", "TEST")
        logger.warn("Diagnostic warn message", "TEST")

        # Simulated network errors inside Wikimedia & DDGS must not raise AttributeError
        with (
            patch("tools.web_images.httpx.Client", side_effect=RuntimeError("DNS lookup failed")),
            patch("ddgs.DDGS", side_effect=RuntimeError("DDGS timeout")),
        ):
            res = fetch_web_images("renewable energy solar panels", count=1)
        self.assertEqual(res, [])

    def test_2_pptx_creation_survives_web_image_exception_and_long_callouts(self) -> None:
        office = OfficeSuiteTool(self.sandbox)
        img_p = self.root / "solar.png"
        img_p.write_bytes(_png_bytes(1200, 780))

        # Long 3-line and 6-line callouts on slides with and without right-side visuals
        slides = [
            {
                "slide_id": "s_1",
                "title": "Solar & Wind Generation Overview",
                "bullets": [
                    "Six presenters examine generation physics, cost curves, and environmental impacts.",
                    "Structured transitions connect primary resource extraction to modern grid reliability.",
                ],
                "callouts": [
                    "Speaker Allocation: Six speakers cover solar, wind, hydro, fossil fuels, nuclear energy, and grid transition strategy across dedicated technical sections with examples.",
                ],
            },
            {
                "slide_id": "s_2",
                "title": "Renewable vs Fossil Grid Economics",
                "bullets": [
                    "Solar and wind carry upfront capital costs with near-zero marginal fuel expenditure.",
                    "Coal and gas generation remain sensitive to volatile international commodity markets.",
                ],
                "callouts": [
                    "Closing Synthesis: Balancing energy security, affordability, and climate goals demands combining rapid renewable expansion with modern utility battery storage, smart grid inverters, high-voltage transmission corridors, and targeted clean firm power across industrial sectors for long-term resilience.",
                ],
            },
        ]

        out_path = self.tmp_desktop / "Energy_Callout_Test.pptx"
        with (
            patch("safety.rollback.ROLLBACK_DIR", self.tmp_rollback),
            patch("tools.web_images.fetch_web_images", side_effect=RuntimeError("Simulated web image crash")),
        ):
            res = office.execute({
                "doc_type": "pptx",
                "filename": str(out_path),
                "title": "Renewable vs Non-Renewable Energy",
                "slides": slides,
                "images": [{"path": str(img_p), "slide_id": "s_2", "title": "Solar Array"}],
                "image_queries": [{"slide_id": "s_1", "visual_kind": "web_photo", "query": "wind turbine"}],
            })

        self.assertTrue(res.success, f"PPTX creation failed: {res.error}")
        self.assertTrue(out_path.is_file(), "Expected PPTX file on disk")
        qa_ok, qa_issues = post_render_qa_audit(out_path, "pptx")
        self.assertTrue(qa_ok, f"Post-render QA failed: {qa_issues}")

        # Verify condensed callout preserved full original detail inside Speaker Notes
        from pptx import Presentation
        prs = Presentation(str(out_path))
        notes_slide_3 = prs.slides[2].notes_slide.notes_text_frame.text
        self.assertIn("high-voltage transmission corridors", notes_slide_3)

    def test_3_user_prompt_topic_extraction_and_end_to_end_desktop_pptx(self) -> None:
        cmd = (
            "can you create a detailed ppt for 6 speakers each having sufficient content "
            "to talk on the topic difference renewable and non renewable energy save the ppt on desktop"
        )
        spec = detect_document_request(cmd)
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(spec.doc_type, "pptx")
        self.assertEqual(spec.speaker_count, 6)
        self.assertEqual(spec.save_dir, "Desktop")

        meta = build_validated_document_metadata(
            cmd,
            doc_type=spec.doc_type,
            style=spec.style,
            explicit_title=spec.clean_title or spec.topic,
            save_dir=spec.save_dir,
        )
        self.assertIn("renewable", meta.clean_title.lower())
        self.assertIn("energy", meta.clean_title.lower())
        for leaked_word in ("ppt", "speakers", "sufficient", "desktop", "save"):
            self.assertNotIn(leaked_word, meta.clean_title.lower(), meta.clean_title)
            self.assertNotIn(leaked_word, meta.filename_stem.lower(), meta.filename_stem)
        self.assertFalse(has_prompt_leakage(meta.clean_title)[0], meta.clean_title)

        # End-to-end orchestrator pipeline must create the verified PPTX on Desktop
        test_db = AriaDatabase(self.root / "aria_reg.db")
        stub_inf = _RenewableEnergyStubInference()
        tools = ToolRegistry()
        tools.register("content_generator", ContentGeneratorTool(stub_inf))
        tools.register("office_suite", OfficeSuiteTool(self.sandbox))
        sec = SecurityEngine(sandbox=self.sandbox)
        orch = Orchestrator(tools=tools, inference_manager=stub_inf, security=sec)

        ctx = _ExecutionContext(
            task_id="t_reg_01",
            conversation_id="c_reg_01",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
            contract=build_task_contract(cmd),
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
            patch("tools.web_images.httpx.Client", side_effect=RuntimeError("Offline network")),
            patch("ddgs.DDGS", side_effect=RuntimeError("Offline DDGS")),
        ):
            res = orch._execute_direct_document_pipeline(cmd, spec, ctx, "", rec, events.append)

        self.assertTrue(res.success, f"Pipeline failed: {res.error}")
        desk_ppts = list(self.tmp_desktop.glob("*.pptx"))
        self.assertEqual(len(desk_ppts), 1, f"Expected 1 PPTX on Desktop, got {desk_ppts}")
        self.assertIn("renewable", desk_ppts[0].stem.lower())
        qa_ok, qa_issues = post_render_qa_audit(desk_ppts[0], "pptx")
        self.assertTrue(qa_ok, f"Generated Desktop PPTX failed QA: {qa_issues}")


if __name__ == "__main__":
    unittest.main()

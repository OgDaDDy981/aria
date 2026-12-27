"""
ARIA — Core Agentic Systemic Regression Suite
Covers all systemic failure classes surfaced by real-world aria.db/aria.log audits:
  1. Approval policy (auto-allow benign Windows apps/settings/URIs; keep dangerous utils BLOCK & untrusted/consequential ASK)
  2. Windows 11 OS settings, MUI theme/wallpaper resolution, and alias discovery (no WinError 2 on settings/control panel/personalizer)
  3. Tier-1 deterministic OS fast-path routing across varied natural phrasings
  4. Non-consecutive deterministic failed-call deduplication in ReAct loop
  5. 'pls try again' / 'retry' replay from persisted rolling_state_json & failed task records
  6. Document topic extraction, wants_visuals ('with the help of figures'), and textbook sectioned trigger
  7. Studio PDF + offline KaTeX rendering via system Chrome/Edge (no ms-playwright download needed) + code-block-aware PDF QA
  8. ContentValidator Python AST syntax guard catching broken matplotlib snippets
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.content_validator import ContentValidator
from core.doc_formatting import extract_clean_document_topic, has_prompt_leakage
from core.intent_contract import build_task_contract
from core.intent_routing import classify_intent, detect_document_request
from core.studio_pdf import render_studio_pdf
from core.template_intel import post_render_qa_audit
from core.document_schema import parse_markdown_to_structured_doc
from safety.security import PermissionLevel, Sandbox, SecurityEngine, SideEffectCategory
from tools.desktop_automation import DesktopAutomationTool
from tools.office_suite import OfficeSuiteTool
from tools.registry import ToolRegistry, ToolResult
from tools.windows_system import (
    find_wallpaper,
    is_trusted_installed_target,
    list_available_wallpapers,
    resolve_settings_uri,
)


class TestApprovalPolicyAndAppDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        self.sec = SecurityEngine(Sandbox())

    def test_benign_windows_apps_and_settings_auto_allowed(self) -> None:
        for app in (
            "settings",
            "control panel",
            "personalization",
            "personalizer",
            "snipping tool",
            "photos",
            "clock",
            "store",
            "windows security",
            "device manager",
            "task manager",
            "ms-settings:personalization-background",
            "ms-settings:network-wifi",
            "windowsdefender:",
            "ms-photos:",
            "ms-screenclip:",
            "calc.exe",
            "notepad",
        ):
            vr = self.sec.validate_app_launch(app)
            self.assertTrue(vr.allowed, f"Expected allowed for {app!r}")
            self.assertEqual(vr.permission, PermissionLevel.AUTO, f"Expected AUTO (no popup) for {app!r}, got {vr.permission}: {vr.reason}")

    def test_os_settings_actions_auto_allowed_and_categorized(self) -> None:
        for action, extra in (
            ("set_wallpaper", {"wallpaper": "glow"}),
            ("list_wallpapers", {}),
            ("open_settings", {"app_name": "wifi"}),
            ("set_theme", {"mode": "dark"}),
            ("volume", {"mode": "toggle_mute"}),
        ):
            vr = self.sec.validate_tool_call("desktop_automation", {"action": action, **extra})
            self.assertTrue(vr.allowed)
            self.assertEqual(vr.permission, PermissionLevel.AUTO, f"{action} should not spam approval")
            self.assertNotEqual(vr.effect_category, SideEffectCategory.AMBIGUOUS_INTERACTIVE)

    def test_dangerous_and_untrusted_still_guarded(self) -> None:
        for bad in ("diskpart.exe", "regedit.exe", "bcdedit", "powershell.exe", "cmd.exe", "ms-msdt:/id PCWDiagnostic", "javascript:alert(1)"):
            vr = self.sec.validate_app_launch(bad)
            self.assertFalse(vr.allowed, f"Expected BLOCK for {bad!r}")
            self.assertEqual(vr.permission, PermissionLevel.BLOCK)

        untrusted = str(Path.home() / "Downloads" / "random_installer.exe")
        self.assertFalse(is_trusted_installed_target(untrusted))
        vr_un = self.sec.validate_app_launch(untrusted)
        self.assertEqual(vr_un.permission, PermissionLevel.ASK)


class TestWindowsWallpaperAndRouting(unittest.TestCase):
    def test_windows_theme_mui_resolution_and_lookup(self) -> None:
        items = list_available_wallpapers()
        self.assertGreater(len(items), 0)
        glow, _ = find_wallpaper("glow")
        self.assertIsNotNone(glow, "Expected Windows 11 'Glow' theme wallpaper to resolve dynamically via MUI")
        self.assertTrue(Path(glow["path"]).is_file())
        self.assertIn("glow", glow["name"].lower())

        missing, cands = find_wallpaper("zz_nonexistent_wallpaper_99999")
        self.assertIsNone(missing)
        self.assertGreater(len(cands), 0)

    def test_settings_uri_resolution(self) -> None:
        self.assertEqual(resolve_settings_uri("wifi"), "ms-settings:network-wifi")
        self.assertEqual(resolve_settings_uri("wallpaper"), "ms-settings:personalization-background")
        self.assertEqual(resolve_settings_uri("personalizer"), "ms-settings:personalization-background")
        self.assertEqual(resolve_settings_uri("bluetooth"), "ms-settings:bluetooth")
        self.assertEqual(resolve_settings_uri("display"), "ms-settings:display")
        self.assertEqual(resolve_settings_uri("windows update"), "ms-settings:windowsupdate")

    def test_desktop_tool_list_wallpapers_and_missing_wallpaper_honest(self) -> None:
        dt = DesktopAutomationTool()
        res_list = dt.execute({"action": "list_wallpapers"})
        self.assertTrue(res_list.success)
        self.assertTrue(res_list.verified)
        self.assertIn("Glow", res_list.output)

        res_miss = dt.execute({"action": "set_wallpaper", "wallpaper": "zz_nonexistent_wallpaper_99999"})
        self.assertFalse(res_miss.success)
        self.assertIn("Available Windows themes", res_miss.error)

    def test_desktop_tool_set_wallpaper_mocked_os_api(self) -> None:
        from tools import windows_system as ws
        dt = DesktopAutomationTool()
        glow, _ = find_wallpaper("glow")
        self.assertIsNotNone(glow)
        fake_u32 = MagicMock()
        fake_u32.SystemParametersInfoW.return_value = 1
        with patch.object(ws.ctypes, "WinDLL", return_value=fake_u32), \
             patch.object(ws, "get_current_wallpaper", return_value=glow["path"]):
            res = dt.execute({"action": "set_wallpaper", "wallpaper": "glow"})
        self.assertTrue(res.success)
        self.assertTrue(res.verified)
        fake_u32.SystemParametersInfoW.assert_called_once()
        self.assertEqual(Path(res.data["path"]).resolve(), Path(glow["path"]).resolve())

    def test_fast_path_os_and_wallpaper_phrasings(self) -> None:
        cases = [
            ("can you change the wallpaper of the desktop for the user the wallpaper name is glow apply it", "set_wallpaper", "wallpaper", "glow"),
            ("set wallpaper to captured motion", "set_wallpaper", "wallpaper", "captured motion"),
            ("apply sunrise as desktop wallpaper", "set_wallpaper", "wallpaper", "sunrise"),
            (r"change wallpaper to C:\Images\hero.png", "set_wallpaper", "wallpaper", r"C:\Images\hero.png"),
            ("list available wallpapers", "list_wallpapers", None, None),
            ("switch to dark mode", "set_theme", "mode", "dark"),
            ("enable light theme", "set_theme", "mode", "light"),
            ("mute volume", "volume", "mode", "toggle_mute"),
            ("turn up volume", "volume", "mode", "up"),
            ("open wifi settings", "open_settings", "app_name", "wifi"),
        ]
        for prompt, exp_action, exp_key, exp_val in cases:
            dec = classify_intent(prompt, has_attachments=False)
            if prompt == "open wifi settings":
                # Either deterministic_app('wifi settings' -> ms-settings:network-wifi) or deterministic_desktop_action(open_settings) is zero-LLM & safe
                self.assertIn(dec.kind, ("deterministic_app", "deterministic_desktop_action"))
                if dec.kind == "deterministic_app":
                    self.assertEqual(dec.payload.get("app_name"), "wifi settings")
                    vr_a = SecurityEngine(Sandbox()).validate_app_launch(dec.payload["app_name"])
                    self.assertEqual(vr_a.permission, PermissionLevel.AUTO)
                    continue
            self.assertEqual(dec.kind, "deterministic_desktop_action", f"Failed kind for {prompt!r}: {dec}")
            self.assertEqual(dec.payload["action"], exp_action, f"Failed action for {prompt!r}: {dec.payload}")
            if exp_key:
                self.assertEqual(dec.payload.get(exp_key), exp_val, f"Failed {exp_key} for {prompt!r}: {dec.payload}")
            ctr = build_task_contract(prompt)
            self.assertEqual(str(ctr.intent), "desktop_operation")
            # Runtime SecurityEngine must auto-allow all benign OS personalization/settings actions without prompting
            sec_chk = SecurityEngine(Sandbox()).validate_tool_call("desktop_automation", {k: v for k, v in dec.payload.items() if k != "route_confidence"}, contract=ctr)
            self.assertEqual(sec_chk.permission, PermissionLevel.AUTO, f"{exp_action} should auto-run without approval popup")

    def test_app_alias_resolution_no_winerror2_on_settings_or_control_panel(self) -> None:
        from tools.window_patterns import APP_REGISTRY
        self.assertEqual(APP_REGISTRY["settings"], "ms-settings:")
        self.assertEqual(APP_REGISTRY["personalizer"], "ms-settings:personalization-background")
        self.assertEqual(APP_REGISTRY["control panel"], "control.exe")


class TestDocumentTopicValidationAndStudioPdf(unittest.TestCase):
    def test_clean_topic_and_visual_detection_on_real_failed_prompts(self) -> None:
        p_norm = (
            "generate a pdf file that is latex based which is a detailed notes for the topic normal distribution "
            "make sure the pdf teaches well the reader with the help of figures and step by step solved examples "
            "for the problem the pdf file must save on the desktop with appropriate name make sure it is detailed "
            "and looks like a attractive textbook"
        )
        spec_n = detect_document_request(p_norm)
        self.assertEqual(spec_n.clean_title, "Normal Distribution")
        self.assertEqual(spec_n.filename_stem, "Normal_Distribution_Notes")
        self.assertTrue(spec_n.wants_visuals, "'with the help of figures' must enable wants_visuals")
        self.assertFalse(has_prompt_leakage(spec_n.clean_title)[0])

        p_ppt = (
            "Make a ppt which is visually attractive the topic will be superposition in quantum physics "
            "add relevent images too make sure there is enough content for 4 people to talk on that topic "
            "also include examples and save it on the desktop with relevent name"
        )
        spec_p = detect_document_request(p_ppt)
        self.assertEqual(spec_p.clean_title, "Superposition in Quantum Physics")
        self.assertTrue(spec_p.wants_visuals)
        self.assertEqual(spec_p.speaker_count, 4)

    def test_content_validator_catches_broken_python_syntax(self) -> None:
        bad_md = (
            "# Normal Distribution\n\n"
            "## Foundation\n\n"
            "The Gaussian curve depends on mean and standard deviation across real-world datasets and probability theory. "
            "Below is an example plotting routine to inspect the density function and verify the empirical rule numerically.\n\n"
            "```python\n"
            "import matplotlib.pyplot as plt\n"
            "plt.axvline(mu, color='k', linestyle='--', label=f'Mean ({mu})'\n"
            "```\n\n"
            "This verifies the empirical rule across one standard deviation around the mean for normal samples.\n"
        )
        res = ContentValidator.validate(bad_md, topic="Normal Distribution", length="short")
        self.assertFalse(res.is_valid)
        self.assertTrue(any("Python code syntax" in iss for iss in res.detected_issues), f"Expected syntax issue, got {res.detected_issues}")

        warn_md = bad_md.replace("label=f'Mean ({mu})'\n", "label=f'Mean ($\\mu$={mu}')\n")
        res_w = ContentValidator.validate(warn_md, topic="Normal Distribution", length="short")
        self.assertTrue(any("invalid escape sequence" in iss for iss in res_w.detected_issues), f"Expected escape warning, got {res_w.detected_issues}")

    def test_studio_pdf_renders_katex_via_system_browser_and_ignores_codeblock_latex(self) -> None:
        md = (
            "# Normal Distribution\n\n"
            "## Mathematical Foundation\n\n"
            "The normal distribution depends on mean $\\mu$ and standard deviation $\\sigma$.\n\n"
            "$$f(x) = \\frac{1}{\\sigma\\sqrt{2\\pi}} e^{-\\frac{(x-\\mu)^2}{2\\sigma^2}}$$\n\n"
            "## Worked Example\n\n"
            "Suppose $X \\sim \\mathcal{N}(500, 10^2)$. Then $Z = (515 - 500)/10 = 1.5$, so $P(X > 515) \\approx 0.0668$.\n\n"
            "## Reference Python Snippet\n\n"
            "```python\n"
            "label = r'Mean ($\\mu$=50)'\n"
            "```\n"
        )
        sdoc = parse_markdown_to_structured_doc(md, fallback_title="Normal Distribution", subject="Normal Distribution")
        code_blocks = [b.text for sec in sdoc.sections for b in sec.blocks if b.kind == "code_block"]
        with tempfile.TemporaryDirectory() as td:
            out_pdf = Path(td) / "normal_dist_test.pdf"
            ok, msg = render_studio_pdf(sdoc, out_pdf, theme="editorial_ivory")
            self.assertTrue(ok, f"Expected Studio PDF via system Chrome/Edge to succeed, got: {msg}")
            self.assertIn("Studio engine", msg)
            qa_ok, qa_issues = post_render_qa_audit(out_pdf, "pdf", code_blocks=code_blocks)
            self.assertTrue(qa_ok, f"Expected code-block-aware PDF QA to pass, got: {qa_issues}")
            self.assertGreater(out_pdf.stat().st_size, 5000)


class TestRetryAndNonConsecutiveDedup(unittest.TestCase):
    def test_failed_call_dedup_blocks_non_consecutive_repeat(self) -> None:
        from core.orchestrator import Orchestrator
        from models.base_client import LLMResponse

        calls: list[dict] = []

        class _FailDesktop:
            DESCRIPTION = "Stub"
            PARAMETERS_SCHEMA = DesktopAutomationTool.PARAMETERS_SCHEMA
            ACTION_SPECS = DesktopAutomationTool.ACTION_SPECS

            def execute(self, params: dict) -> ToolResult:
                calls.append(dict(params))
                return ToolResult(success=False, error=f"Could not launch '{params.get('app_name')}' (WinError 2)")

        reg = ToolRegistry()
        reg.register("desktop_automation", _FailDesktop())

        turns = [
            LLMResponse(text="", model="qwen3.5:4b", tool_calls=[{"function": {"name": "desktop_automation", "arguments": {"action": "open_app", "app_name": "settings"}}}], success=True),
            LLMResponse(text="", model="qwen3.5:4b", tool_calls=[{"function": {"name": "desktop_automation", "arguments": {"action": "open_app", "app_name": "personalizer"}}}], success=True),
            LLMResponse(text="", model="qwen3.5:4b", tool_calls=[{"function": {"name": "desktop_automation", "arguments": {"action": "open_app", "app_name": "settings"}}}], success=True),
            LLMResponse(text="Could not open settings or personalizer.", model="qwen3.5:4b", tool_calls=[], success=True),
        ]
        inf = MagicMock()
        inf.chat_with_tools.side_effect = turns
        inf.generate_json.return_value = LLMResponse(text="{}", model="qwen3.5:4b", success=False)
        inf.get_profile_config.return_value = {"num_ctx": 4096, "max_tokens": 2048}

        orch = Orchestrator(reg, inf, SecurityEngine(Sandbox()))
        ctr = build_task_contract("open nonexistent desktop settings dialog")
        ctr.allow_unscoped_tools = True
        ctr.allowed_tools = ["desktop_automation"]
        ctr.forbidden_tools = []
        from core.recovery import RecoveryEngine
        res = orch._run_autonomous_loop("open nonexistent desktop settings dialog", _build_ctx("t-dedup"), [], "", RecoveryEngine(inf), lambda e: None, contract=ctr)
        # 'settings' must only execute ONCE even though 'personalizer' ran in between
        self.assertEqual([c["app_name"] for c in calls], ["settings", "personalizer"])
        self.assertIsNotNone(res)

    def test_try_again_replays_last_failed_task_from_rolling_state(self) -> None:
        from core.orchestrator import Orchestrator
        from memory.database import AriaDatabase

        with tempfile.TemporaryDirectory() as td:
            tdb = AriaDatabase(Path(td) / "retry_test.db")
            try:
                conv_raw = tdb.create_conversation("Retry Regression Test")
                conv_id = conv_raw.get("id", "") if isinstance(conv_raw, dict) else str(conv_raw or "")
                tdb.update_conversation_rolling_state(conv_id, {
                    "last_task_id": "t-prev-fail",
                    "last_command": "list available wallpapers",
                    "last_outcome": "failed",
                    "last_error": "simulated failure",
                })
                reg = ToolRegistry()
                reg.register("desktop_automation", DesktopAutomationTool())
                inf = MagicMock()
                orch = Orchestrator(reg, inf, SecurityEngine(Sandbox()))
                with patch("core.orchestrator.db", tdb), patch("core.orchestrator_context.db", tdb):
                    res = orch.execute_command("pls try again", task_id="t-retry-1", conversation_id=conv_id)
                self.assertTrue(res.success, f"Expected retry to replay 'list available wallpapers' cleanly, got: {res.error} / {res.final_output}")
                self.assertEqual(res.command, "list available wallpapers")
                self.assertIn("Glow", res.final_output)
            finally:
                tdb.checkpoint_and_close()


def _build_ctx(tid: str):
    import threading, time
    from core.orchestrator_types import _ExecutionContext
    from safety.security import AuthorizationLedger
    return _ExecutionContext(
        task_id=tid,
        conversation_id="",
        cancel_event=threading.Event(),
        pause_event=threading.Event(),
        started_at=time.perf_counter(),
        last_progress_at=time.perf_counter(),
        auth_ledger=AuthorizationLedger(task_id=tid),
    )


if __name__ == "__main__":
    unittest.main()

"""
Regression tests covering the 5 systemic desktop/browser/vision failure classes
exposed by trace d9d58f31 ("open gmail.com in google chrome ... and write a birthday invitation email"):
1. Verifier never false-positives on open_app alone for multi-step/email/unverified/narrated tasks.
2. Desktop key-press aliases (press_enter -> shortcut enter) eliminate wasted schema errors.
3. Anti-double-paste guard converts redundant type_and_submit(X) after unverified type_text(X) into shortcut(enter).
4. Zero accessible UI controls on open_app/inspect_controls automatically trigger one som_inspect vision pass.
5. Premature narration ("Next, I will..." / "page is now loading") steers the loop instead of exiting early.
6. Browser open_app passes validated http(s) launch_url straight to Popen (rejects unsafe schemes).
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.contracts import IntentCategory, OutcomeRequirement, OutcomeStatus, ResponseMode, TaskContract
from core.orchestrator import Orchestrator
from core.verifier import VerificationEngine
from models.base_client import LLMResponse
from safety.security import PermissionLevel, Sandbox, SecurityEngine
from tools.desktop_automation import DesktopAutomationTool
from tools.registry import ToolRegistry, ToolResult


def _make_gmail_contract(include_post_launch: bool = True) -> TaskContract:
    outcomes = [OutcomeRequirement("desktop_action_verified", "Requested desktop outcome verified")]
    if include_post_launch:
        outcomes.append(OutcomeRequirement("post_launch_action_verified", "Follow-up action verified"))
    return TaskContract(
        raw_command="open gmail.com in google chrome the normal one not the chromnium and write a birthday invitation email to shukla.shank981@gmail.com",
        normalized_command="open gmail.com in google chrome the normal one not the chromnium and write a birthday invitation email to shukla.shank981@gmail.com",
        intent=IntentCategory.DESKTOP_OPERATION,
        response_mode=ResponseMode.ACTION_RESULT,
        objective="open gmail.com in google chrome and write a birthday invitation email to shukla.shank981@gmail.com",
        application="Google Chrome",
        service="gmail.com",
        operation_details={"target_url": "https://gmail.com"},
        allowed_tools=["desktop_automation"],
        forbidden_tools=["browser_control"],
        action_mode="executable",
        required_outcomes=outcomes,
    )


class _StubSecurity:
    def validate_tool_call(self, tool_name, params, **kwargs):
        from types import SimpleNamespace
        return SimpleNamespace(
            allowed=True,
            permission=PermissionLevel.AUTO,
            permission_level=PermissionLevel.AUTO,
            level=PermissionLevel.AUTO,
            risk_level="low",
            requires_approval=False,
            reason="test auto",
            effect_category="",
            bound_target="",
            resolved_params=dict(params),
        )


class TestDesktopMultistepAndVisionEscalation(unittest.TestCase):
    def test_verifier_rejects_open_app_only_for_multistep_gmail_task(self) -> None:
        ver = VerificationEngine()
        ctr = _make_gmail_contract(include_post_launch=False)
        steps = [
            {
                "step_number": 1,
                "tool_name": "desktop_automation",
                "params": {"action": "open_app", "app_name": "Google Chrome"},
                "success": True,
                "output": "Launched 'Google Chrome' (no named controls found)",
                "data": {"process_active": True, "evidence_level": "app_state_achieved", "labeled_control_count": 0},
                "verified": True,
            },
            {
                "step_number": 2,
                "tool_name": "desktop_automation",
                "params": {"action": "type_text", "content": "gmail.com"},
                "success": True,
                "output": "Pasted 9 chars into 'active window' (UIA read-back unavailable; unverified)",
                "data": {},
                "verified": False,
            },
        ]
        rep = ver.verify_task(
            ctr.raw_command,
            steps,
            contract=ctr,
            final_output="Google Chrome has been launched. Next, I will navigate to Gmail's compose interface.",
        )
        self.assertFalse(rep.verified)
        self.assertEqual(rep.outcomes[0]["status"], OutcomeStatus.UNVERIFIED)

        # Same guard on explicit post_launch_action_verified outcome
        ctr2 = _make_gmail_contract(include_post_launch=True)
        rep2 = ver.verify_task(ctr2.raw_command, steps, contract=ctr2, final_output="Done launching Chrome.")
        self.assertFalse(rep2.verified)
        by_key = {o["key"]: o["status"] for o in rep2.outcomes}
        self.assertEqual(by_key["post_launch_action_verified"], OutcomeStatus.UNVERIFIED)

    def test_verifier_still_passes_single_step_open_app_and_verified_post_launch(self) -> None:
        ver = VerificationEngine()
        single_ctr = TaskContract(
            raw_command="open notepad",
            normalized_command="open notepad",
            intent=IntentCategory.DESKTOP_OPERATION,
            response_mode=ResponseMode.ACTION_RESULT,
            objective="open notepad",
            application="Notepad",
            allowed_tools=["desktop_automation"],
            required_outcomes=[OutcomeRequirement("desktop_action_verified", "Desktop action verified")],
        )
        rep_single = ver.verify_task(
            "open notepad",
            [{
                "step_number": 1,
                "tool_name": "desktop_automation",
                "params": {"action": "open_app", "app_name": "Notepad"},
                "success": True,
                "output": "Launched Notepad",
                "data": {"window_title": "Untitled - Notepad", "process_active": True, "evidence_level": "app_state_achieved"},
                "verified": True,
            }],
            contract=single_ctr,
            final_output="Opened Notepad.",
        )
        self.assertTrue(rep_single.verified)

        gmail_ctr = _make_gmail_contract(include_post_launch=True)
        rep_multi = ver.verify_task(
            gmail_ctr.raw_command,
            [
                {
                    "step_number": 1,
                    "tool_name": "desktop_automation",
                    "params": {"action": "open_app", "app_name": "Google Chrome"},
                    "success": True,
                    "data": {"process_active": True, "evidence_level": "app_state_achieved"},
                    "verified": True,
                },
                {
                    "step_number": 2,
                    "tool_name": "desktop_automation",
                    "params": {"action": "som_click", "ref": "s3"},
                    "success": True,
                    "data": {"evidence_level": "observed", "state_changed": True},
                    "verified": True,
                },
            ],
            contract=gmail_ctr,
            final_output="Composed the birthday invitation draft to shukla.shank981@gmail.com in Gmail.",
        )
        self.assertTrue(rep_multi.verified)

    def test_orchestrator_alias_antidoublepaste_som_escalation_and_narration_steer(self) -> None:
        recorded_calls: list[dict] = []
        reg = ToolRegistry()

        class _FakeDesktopTool:
            DESCRIPTION = "Fake desktop tool"
            PARAMETERS_SCHEMA = DesktopAutomationTool.PARAMETERS_SCHEMA
            ACTION_SPECS = DesktopAutomationTool.ACTION_SPECS

            def execute(self, params: dict) -> ToolResult:
                recorded_calls.append(dict(params))
                act = str(params.get("action") or "")
                if act == "open_app":
                    return ToolResult(
                        success=True,
                        output="Launched 'Google Chrome' via agent-desktop (changed=True)\nControls in 'Google Chrome':\n(no named controls found)",
                        data={"app_name": "Google Chrome", "process_active": True, "labeled_control_count": 0, "needs_visual_grounding": True, "changed": True, "evidence_level": "app_state_achieved"},
                        verified=True,
                    )
                if act == "som_inspect":
                    return ToolResult(
                        success=True,
                        output="Visual refs: [s1] Compose button, [s2] Address bar",
                        data={"evidence_level": "observed", "labeled_control_count": 2},
                        verified=True,
                    )
                if act == "type_text":
                    return ToolResult(
                        success=True,
                        output="Pasted 9 chars into 'active window' (UIA read-back unavailable; unverified)",
                        data={},
                        verified=False,
                    )
                if act == "shortcut":
                    return ToolResult(
                        success=True,
                        output=f"Sent shortcut {params.get('shortcut')}",
                        data={"evidence_level": "observed", "state_changed": True},
                        verified=True,
                    )
                return ToolResult(success=False, error=f"unexpected {act}")

        reg.register("desktop_automation", _FakeDesktopTool())
        llm_turns: list[LLMResponse] = [
            LLMResponse(text="", model="qwen3.5:9b-text", provider="ollama", success=True, tool_calls=[{"function": {"name": "desktop_automation", "arguments": {"action": "open_app", "app_name": "Google Chrome"}}}]),
            LLMResponse(text="", model="qwen3.5:9b-text", provider="ollama", success=True, tool_calls=[{"function": {"name": "desktop_automation", "arguments": {"action": "type_text", "content": "gmail.com"}}}]),
            # Redundant type_and_submit("gmail.com") directly after unverified type_text("gmail.com") -> anti-double-paste converts to shortcut("enter")!
            LLMResponse(text="", model="qwen3.5:9b-text", provider="ollama", success=True, tool_calls=[{"function": {"name": "desktop_automation", "arguments": {"action": "type_and_submit", "content": "gmail.com"}}}]),
            # Hallucinated press_tab -> normalized to shortcut("tab") without schema error
            LLMResponse(text="", model="qwen3.5:9b-text", provider="ollama", success=True, tool_calls=[{"function": {"name": "desktop_automation", "arguments": {"action": "press_tab"}}}]),
            # Premature narration -> must be steered instead of exiting!
            LLMResponse(text="The page is now loading. Next, I will navigate to Gmail's compose interface.", model="qwen3.5:9b-text", provider="ollama", success=True, tool_calls=[]),
            LLMResponse(text="Gmail opened and the compose button requires manual sign-in first (blocked by Google login).", model="qwen3.5:9b-text", provider="ollama", success=True, tool_calls=[]),
        ]
        seen_prompts: list[list[dict]] = []

        class _FakeInf:
            def get_profile_config(self, *a, **kw):
                return "balanced", {"num_ctx": 8192, "max_tokens": 3072}, "test"

            def chat_with_tools(self, messages, **kwargs):
                seen_prompts.append([dict(m) for m in messages])
                idx = min(len(seen_prompts) - 1, len(llm_turns) - 1)
                return llm_turns[idx]

        ctr = _make_gmail_contract(include_post_launch=True)
        orch = Orchestrator(reg, _FakeInf(), _StubSecurity())
        import tempfile
        from memory.database import AriaDatabase
        with tempfile.TemporaryDirectory() as td:
            tdb = AriaDatabase(Path(td) / "test_aria.db")
            try:
                with patch("core.orchestrator.build_task_contract", return_value=ctr), \
                     patch("core.orchestrator.db", tdb), \
                     patch("core.orchestrator_context.db", tdb):
                    res = orch.execute_command(ctr.raw_command, requested_mode="operate")
                saved_auto = [w for w in tdb.list_workflows() if w.get("auto_learned")]
                self.assertEqual(saved_auto, [], "Blind desktop keystroke recipes must never be auto-learned.")
            finally:
                tdb.checkpoint_and_close()

        actions_run = [c["action"] for c in recorded_calls]
        # 1. open_app with 0 controls auto-triggered som_inspect WITH app_name!
        self.assertIn("som_inspect", actions_run)
        som_call = next(c for c in recorded_calls if c["action"] == "som_inspect")
        self.assertEqual(som_call.get("app_name"), "Google Chrome")
        # 2. launch_url forwarded automatically via _trusted_meta!
        open_call = next(c for c in recorded_calls if c["action"] == "open_app")
        self.assertEqual((open_call.get("_trusted_meta") or {}).get("launch_url"), "https://gmail.com")
        # 3. press_tab normalized AND redundant type_and_submit("gmail.com") blocked from double-pasting, preserving app_name!
        self.assertNotIn("press_tab", actions_run)
        self.assertNotIn("type_and_submit", actions_run)
        sc_calls = [(c.get("shortcut"), c.get("app_name")) for c in recorded_calls if c["action"] == "shortcut"]
        self.assertEqual(sc_calls, [("enter", "Google Chrome"), ("tab", "Google Chrome")])
        # 4. Premature narration triggered a final turn with the vision-aware SYSTEM REMINDER
        self.assertEqual(len(seen_prompts), 6)
        self.assertIn("som_inspect", str(seen_prompts[5][-1].get("content") or ""))
        self.assertIn("Do NOT stop after announcing", str(seen_prompts[5][-1].get("content") or ""))
        self.assertTrue(res.final_output)

    def test_open_app_browser_passes_validated_launch_url_only(self) -> None:
        da = DesktopAutomationTool()
        launched_cmds: list[list[str]] = []
        started_files: list[str] = []

        def _fake_popen(cmd, **kw):
            launched_cmds.append(list(cmd))
            m = MagicMock()
            m.pid = 4242
            return m

        with patch.object(da, "_resolve_app_executable", return_value=r"C:\Program Files\Google\Chrome\Application\chrome.exe"), \
             patch.object(da, "_should_use_agent_desktop", return_value=False), \
             patch("tools.desktop_automation.os.startfile", side_effect=started_files.append), \
             patch("tools.desktop_automation.subprocess.Popen", side_effect=_fake_popen), \
             patch("tools.desktop_automation.find_window_by_pattern", return_value=None), \
             patch("tools.desktop_automation.time.sleep"):
            da._open_app({"app_name": "Google Chrome", "_trusted_meta": {"launch_url": "https://gmail.com"}})
            da._open_app({"app_name": "Google Chrome", "_trusted_meta": {"launch_url": "javascript:alert(1)"}})

        self.assertEqual(launched_cmds, [[r"C:\Program Files\Google\Chrome\Application\chrome.exe", "https://gmail.com"]])
        self.assertEqual(started_files, [r"C:\Program Files\Google\Chrome\Application\chrome.exe"])

    def test_resolve_app_executable_resolves_real_chrome_path(self) -> None:
        import os
        import tempfile
        da = DesktopAutomationTool()
        da._app_cache = {}
        with patch.object(da, "_save_cache"), \
             patch("memory.database.db.save_env_hint"):
            exe = da._resolve_app_executable("Google Chrome")
        if os.name == "nt" and Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe").is_file():
            self.assertNotEqual(exe.lower(), "chrome.exe", "Bare 'chrome.exe' breaks Popen with WinError 2")
            self.assertTrue(os.path.exists(exe), f"Resolved Chrome path must exist on disk: {exe}")
            self.assertTrue(exe.lower().endswith("chrome.exe"))

    def test_open_app_falls_back_when_launch_url_exe_missing_on_path(self) -> None:
        da = DesktopAutomationTool()
        started_files: list[str] = []
        popen_calls: list[list[str]] = []
        with patch.object(da, "_resolve_app_executable", return_value="chrome.exe"), \
             patch.object(da, "_should_use_agent_desktop", return_value=False), \
             patch("tools.desktop_automation.os.path.exists", return_value=False), \
             patch("tools.desktop_automation.shutil.which", return_value=None), \
             patch("tools.desktop_automation.os.startfile", side_effect=started_files.append), \
             patch("tools.desktop_automation.subprocess.Popen", side_effect=lambda c, **kw: popen_calls.append(list(c))), \
             patch("tools.desktop_automation.find_window_by_pattern", return_value=None), \
             patch("tools.desktop_automation.time.sleep"):
            da._open_app({"app_name": "Google Chrome", "_trusted_meta": {"launch_url": "https://gmail.com"}})
        non_telemetry_popens = [c for c in popen_calls if not (c and "nvidia-smi" in str(c[0]).lower())]
        self.assertEqual(non_telemetry_popens, [])
        self.assertEqual(started_files, ["chrome.exe"])

    def test_contrastive_not_clauses_do_not_drop_auto_mode_tools(self) -> None:
        from core.intent_contract import build_task_contract
        from core.intent_routing import analyze_command_semantics, extract_named_entities

        p_gmail = "open gmail.com in google chrome the normal one not the chromnium and write a birthday invitation email to the shukla.shank981@gmail.com"
        for mode in ("auto", "operate"):
            ctr = build_task_contract(p_gmail, requested_mode=mode)
            self.assertNotEqual(ctr.allowed_tools, [], f"mode={mode} must keep executable tools for Gmail prompt")
            self.assertNotIn("open_browser", ctr.exclusions)
            self.assertEqual((ctr.operation_details or {}).get("target_url"), "https://gmail.com")

        p_yt = "open youtube.com in google chrome not edge and play a song"
        ctr_yt = build_task_contract(p_yt, requested_mode="auto")
        self.assertIn("desktop_automation", ctr_yt.allowed_tools)
        self.assertIn("browser_control", ctr_yt.allowed_tools)
        self.assertNotIn("open_browser", ctr_yt.exclusions)
        apps_yt = [e.raw_text for e in extract_named_entities(p_yt) if e.entity_type == "application"]
        self.assertEqual(apps_yt, ["Google Chrome"])

        ctr_np = build_task_contract("open notepad, do not open chrome", requested_mode="auto")
        self.assertIn("open_browser", ctr_np.exclusions)
        self.assertNotIn("open_app", ctr_np.exclusions)
        self.assertIn("desktop_automation", ctr_np.allowed_tools)

        ctr_plot = build_task_contract("plot sin(x), not python code", requested_mode="auto")
        self.assertIn("visualizer", ctr_plot.allowed_tools)
        self.assertIn("source_code", ctr_plot.exclusions)

        sem_dn = analyze_command_semantics("do not open chrome")
        self.assertEqual(sem_dn["affirmative_text"], "")
        self.assertIn("open_browser", sem_dn["exclusions"])

    def test_auto_learned_blind_keyboard_routine_blocked(self) -> None:
        import tempfile
        from core.orchestrator_types import _ExecutionContext
        from memory.database import AriaDatabase
        import threading

        with tempfile.TemporaryDirectory() as td:
            tdb = AriaDatabase(Path(td) / "rt.db")
            try:
                ctx = _ExecutionContext(task_id="t1", conversation_id="", cancel_event=threading.Event(), pause_event=threading.Event())
                steps = [
                    {"tool_name": "desktop_automation", "params": {"action": "open_app", "app_name": "Google Chrome"}, "success": True, "verified": True},
                    {"tool_name": "desktop_automation", "params": {"action": "type_text", "content": "gmail.com"}, "success": True, "verified": False},
                    {"tool_name": "desktop_automation", "params": {"action": "shortcut", "shortcut": "enter"}, "success": True, "verified": False},
                ]
                with patch("core.orchestrator_context.db", tdb):
                    Orchestrator._maybe_learn_procedural_routine("open gmail.com in google chrome", ctx, steps, True)
                self.assertEqual([w for w in tdb.list_workflows() if w.get("auto_learned")], [])

                # Pre-existing legacy blind auto-learned routine must be bypassed instead of replayed
                tdb.save_routine(
                    name="Legacy blind Gmail",
                    description="bad legacy routine",
                    command_template="open gmail.com in google chrome",
                    steps=[{"tool_name": s["tool_name"], "params": s["params"]} for s in steps],
                    auto_learned=True,
                )
                reg = ToolRegistry()
                called = []

                class _TrackDT:
                    DESCRIPTION = "Track"
                    PARAMETERS_SCHEMA = DesktopAutomationTool.PARAMETERS_SCHEMA
                    ACTION_SPECS = DesktopAutomationTool.ACTION_SPECS
                    def execute(self, params):
                        called.append(params)
                        return ToolResult(success=False, error="should not replay legacy blind routine")

                reg.register("desktop_automation", _TrackDT())
                inf = MagicMock()
                inf.get_profile_config.return_value = ("balanced", {"num_ctx": 4096, "max_tokens": 1024}, "test")
                inf.chat_with_tools.return_value = LLMResponse(text="Blocked by Google sign-in.", model="qwen3.5:9b-text", provider="ollama", success=True)
                orch = Orchestrator(reg, inf, _StubSecurity())
                with patch("core.orchestrator.db", tdb), patch("core.orchestrator_context.db", tdb):
                    orch.execute_command("open gmail.com in google chrome", requested_mode="operate")
                self.assertEqual(called, [], "Legacy auto-learned blind keystroke routine must not replay.")
            finally:
                tdb.checkpoint_and_close()

    def test_voice_clean_for_speech_strips_emojis(self) -> None:
        from core.voice import VoiceManager
        cleaned = VoiceManager._clean_for_speech("Hello! 🎉 Party invitation ✨ **Click** `here`")
        self.assertNotIn("🎉", cleaned)
        self.assertNotIn("✨", cleaned)
        self.assertIn("Hello!", cleaned)
        self.assertIn("Party invitation", cleaned)


if __name__ == "__main__":
    unittest.main()

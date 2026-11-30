"""Separated Tier-A / Tier-B Unit & Contract Tests for ARIA Architectural Repairs."""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.contracts import DeliverableType, IntentCategory, ResponseMode, TaskContract
from core.intent import (
    build_task_contract,
    classify_intent,
    detect_canvas_request,
    extract_named_entities,
    resolve_contextual_topic,
)
from core.orchestrator import Orchestrator, _ExecutionContext
from core.prompts import EXECUTION_ORCHESTRATOR_PROMPT, RESPONSE_SYSTEM_PROMPT, build_chat_system_prompt
from core.recovery import RecoveryEngine
from memory.database import AriaDatabase
from safety.security import SecurityEngine
from models.base_client import LLMResponse
from tools.registry import ToolRegistry, ToolResult


class _StubTool:
    def __init__(self, name: str):
        self.NAME = name
        self.DESCRIPTION = f"Stub {name}"
        self.PARAMETERS_SCHEMA = {"type": "object", "properties": {}, "required": []}

    def execute(self, params, **kwargs):
        return ToolResult(success=True, output=f"{self.NAME} ok")


class _SequenceFakeInference:
    """Typed LLMResponse-only fake inference for deterministic unit tests (never returns dicts)."""

    def __init__(self, json_responses=None, chat_responses=None, tool_responses=None):
        self._json_responses = list(json_responses or [])
        self._chat_responses = list(chat_responses or [])
        self._tool_responses = list(tool_responses or [])
        self.json_calls: list[dict] = []
        self.chat_calls: list[dict] = []
        self.tool_calls: list[dict] = []

    def generate_json(self, **kwargs):
        self.json_calls.append(kwargs)
        if self._json_responses:
            return self._json_responses.pop(0)
        return LLMResponse(text="{}", model="fake", provider="fake", success=True)

    def generate(self, **kwargs):
        self.chat_calls.append(kwargs)
        if self._chat_responses:
            return self._chat_responses.pop(0)
        return LLMResponse(text="OK", model="fake", provider="fake", success=True)

    def chat(self, messages, system_prompt="", **kwargs):
        self.chat_calls.append({"messages": list(messages), "system_prompt": system_prompt, **kwargs})
        if self._chat_responses:
            return self._chat_responses.pop(0)
        return LLMResponse(text="OK", model="fake", provider="fake", success=True)

    def chat_with_tools(self, **kwargs):
        self.tool_calls.append(kwargs)
        if self._tool_responses:
            return self._tool_responses.pop(0)
        return LLMResponse(text="Done.", model="fake", provider="fake", success=True, tool_calls=[])


def _make_stub_registry() -> ToolRegistry:
    reg = ToolRegistry()
    for name in (
        "visualizer",
        "file_manager",
        "office_suite",
        "content_generator",
        "code_runner",
        "browser_control",
        "desktop_automation",
        "system_info",
    ):
        reg.register(name, _StubTool(name), description=f"Stub {name}", parameters={"type": "object", "properties": {}, "required": []})
    return reg


class TestP0ArchitecturalRepairs(unittest.TestCase):
    def test_llm_response_dataclass_has_no_get_and_recovery_handles_real_responses(self) -> None:
        self.assertFalse(hasattr(LLMResponse(text="{}", model="fake"), "get"))

        reg = _make_stub_registry()
        sec = SecurityEngine()
        valid_graph_json = (
            '{"version": 1, "blocks": [{"type": "math_graph", "title": "Damped Cosine", '
            '"data": {"expressions": [{"expr": "exp(-0.2*x)*cos(3*x)"}], "x_min": 0, "x_max": 10}}]}'
        )
        fake_inf = _SequenceFakeInference(
            json_responses=[
                LLMResponse(text=valid_graph_json, model="fake", provider="fake", tokens_used=37, success=True),
                LLMResponse(text="not valid json {{{", model="fake", provider="fake", tokens_used=11, success=True),
                LLMResponse(text="", model="fake", provider="fake", tokens_used=0, success=False, error="Ollama timeout"),
                LLMResponse(text="", model="fake", provider="fake", tokens_used=0, success=False, user_cancelled=True, error="Cancelled"),
            ]
        )
        orch = Orchestrator(tools=reg, inference_manager=fake_inf, security=sec)

        # Case 1: valid JSON LLMResponse
        ctx1 = _ExecutionContext(
            task_id="t-rec-1",
            conversation_id="c-rec",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
        )
        contract = build_task_contract("Plot damped cosine oscillation")
        steps1: list[dict] = []
        emitted1: list[dict] = []
        orch._recover_visual_deliverables(
            command="Plot damped cosine oscillation",
            contract=contract,
            ctx=ctx1,
            step_records=steps1,
            raw_candidates=[],
            msg_id="101",
            emit=emitted1.append,
        )
        self.assertEqual(ctx1.total_tokens, 37)
        self.assertEqual(len(ctx1.components), 1)
        self.assertEqual(ctx1.components[0]["type"], "math_graph")
        self.assertTrue(steps1[-1]["success"])
        self.assertTrue(any(e.get("type") == "visual_component" for e in emitted1))
        # Recovery prompt must not inject an unrelated hardcoded parabola equation
        self.assertNotIn("a * x^2 + b * x + c", fake_inf.json_calls[0]["prompt"])

        # Case 2: malformed JSON LLMResponse
        ctx2 = _ExecutionContext(
            task_id="t-rec-2",
            conversation_id="c-rec",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
        )
        steps2: list[dict] = []
        orch._recover_visual_deliverables(
            command="Plot damped cosine oscillation",
            contract=contract,
            ctx=ctx2,
            step_records=steps2,
            raw_candidates=[],
            msg_id="102",
            emit=lambda _: None,
        )
        self.assertEqual(ctx2.total_tokens, 11)
        self.assertFalse(steps2[-1]["success"])
        self.assertTrue(steps2[-1]["error"])

        # Case 3: failed LLMResponse
        ctx3 = _ExecutionContext(
            task_id="t-rec-3",
            conversation_id="c-rec",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
        )
        steps3: list[dict] = []
        orch._recover_visual_deliverables(
            command="Plot damped cosine oscillation",
            contract=contract,
            ctx=ctx3,
            step_records=steps3,
            raw_candidates=[],
            msg_id="103",
            emit=lambda _: None,
        )
        self.assertFalse(steps3[-1]["success"])
        self.assertIn("Ollama timeout", steps3[-1]["error"])

        # Case 4: cancelled LLMResponse
        ctx4 = _ExecutionContext(
            task_id="t-rec-4",
            conversation_id="c-rec",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
        )
        steps4: list[dict] = []
        orch._recover_visual_deliverables(
            command="Plot damped cosine oscillation",
            contract=contract,
            ctx=ctx4,
            step_records=steps4,
            raw_candidates=[],
            msg_id="104",
            emit=lambda _: None,
        )
        self.assertFalse(steps4[-1]["success"])

    def test_educational_coding_prompts_route_to_chat_with_zero_tools(self) -> None:
        prompts = [
            "Can you teach me the code for traversal of tree in DSA in C language in the most ez way possible ?? also explain the logic",
            "could you pls explain how linked list works in C with simple code?",
            "can u show me how dijkstra algorithm is written in python and explain it",
            "hey aria, teach me binary search in c++ in an easy way",
            "can u pls exlpain recursion with a small python exmple?",
        ]
        for q in prompts:
            dec = classify_intent(q)
            self.assertEqual(dec.kind, "chat", f"Expected 'chat' for educational prompt: {q!r}, got {dec.kind}")
            c = build_task_contract(q)
            self.assertEqual(c.intent, IntentCategory.CODE_GENERATION, f"Bad intent for {q!r}: {c.intent}")
            self.assertTrue(c.code_requested, f"Expected code_requested=True for {q!r}")
            self.assertEqual(c.response_mode, ResponseMode.PROGRAMMING, f"Bad mode for {q!r}: {c.response_mode}")
            self.assertIn(DeliverableType.SOURCE_CODE, {d.type for d in c.deliverables}, f"Missing SOURCE_CODE for {q!r}")
            self.assertEqual(c.allowed_tools, [], f"Educational coding prompt must have [] tools: {q!r} -> {c.allowed_tools}")
            self.assertFalse(c.is_tool_allowed("code_runner")[0])
            self.assertFalse(c.is_tool_allowed("browser_control")[0])

    def test_explicit_code_execution_routes_to_code_runner(self) -> None:
        for q in (
            "Run my tree_traversal.c file and check the output",
            "Compile and execute a C program for inorder tree traversal",
        ):
            dec = classify_intent(q)
            self.assertEqual(dec.kind, "agentic", f"Expected 'agentic' for exec prompt: {q!r}")
            c = build_task_contract(q)
            self.assertEqual(c.intent, IntentCategory.CODE_EXECUTION)
            self.assertIn("code_runner", c.allowed_tools)

    def test_empty_allowlist_means_no_tools_not_all_tools(self) -> None:
        c = TaskContract(
            raw_command="Hello there",
            normalized_command="hello there",
            intent=IntentCategory.GENERAL_CONVERSATION,
            response_mode=ResponseMode.SHORT_ANSWER,
            objective="Respond naturally",
            allowed_tools=[],
        )
        reg = _make_stub_registry()
        for tool_name in (
            "code_runner",
            "browser_control",
            "desktop_automation",
            "file_manager",
            "office_suite",
            "content_generator",
            "visualizer",
            "system_info",
        ):
            allowed, _ = c.is_tool_allowed(tool_name)
            self.assertFalse(allowed, f"Empty allowlist must deny {tool_name}")

        self.assertEqual(reg.get_ollama_tools([]), [])
        self.assertGreaterEqual(len(reg.get_ollama_tools(None)), 8)

        spoofed_tool_resp = LLMResponse(
            text="",
            model="fake",
            provider="fake",
            success=True,
            tool_calls=[{"function": {"name": "code_runner", "arguments": {"language": "python", "code": "print(1)"}}}],
        )
        final_resp = LLMResponse(text="Direct text reply.", model="fake", provider="fake", success=True, tool_calls=[])
        fake_inf = _SequenceFakeInference(tool_responses=[spoofed_tool_resp, final_resp])
        sec = SecurityEngine()
        orch = Orchestrator(tools=reg, inference_manager=fake_inf, security=sec)
        ctx = _ExecutionContext(
            task_id="t-empty-tools",
            conversation_id="c-empty-tools",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
        )
        res = orch._run_autonomous_loop(
            command="Hello there",
            ctx=ctx,
            attachments=[],
            ctx_snippet="",
            rec_engine=RecoveryEngine(fake_inf),
            emit=lambda _: None,
            contract=c,
        )
        self.assertEqual(fake_inf.tool_calls[0]["tools"], [])
        self.assertEqual(res.steps, [])
        self.assertIn("Direct text reply", res.final_output)

    def test_no_unrestricted_8_tool_fallback_and_classifier_syncs_all_fields(self) -> None:
        for q in (
            "Can you teach me the code for traversal of tree in DSA in C language in the most ez way possible ?? also explain the logic",
            "check how tcp works and debug my understanding",
            "create a mental plan for learning algorithms",
            "walk me through how hash tables handle collisions in detail",
        ):
            c = build_task_contract(q)
            self.assertNotEqual(len(c.allowed_tools), 8, f"Unrestricted 8-tool fallback leaked on {q!r}: {c.allowed_tools}")
            self.assertEqual(c.allowed_tools, [], f"Conversational/ambiguous query leaked tools ({q!r}): {c.allowed_tools}")

        fake_inf = _SequenceFakeInference(
            json_responses=[
                LLMResponse(
                    text='{"intent":"file_management","objective":"Inspect downloads folder","allowed_tools":["file_manager"],"deliverables":["file"]}',
                    model="fake",
                    provider="fake",
                    success=True,
                )
            ]
        )
        c_amb = build_task_contract("check that downloads stuff and clean it up", inference_manager=fake_inf)
        self.assertEqual(c_amb.intent, IntentCategory.FILE_MANAGEMENT)
        self.assertEqual(c_amb.allowed_tools, ["file_manager"])
        self.assertNotIn("browser_control", c_amb.allowed_tools)
        self.assertNotIn("code_runner", c_amb.allowed_tools)

    def test_no_mjo_leak_in_prompts_while_entity_preservation_works(self) -> None:
        self.assertNotIn("mjo", EXECUTION_ORCHESTRATOR_PROMPT.lower())
        self.assertNotIn("madden-julian", EXECUTION_ORCHESTRATOR_PROMPT.lower())
        self.assertNotIn("mjo", RESPONSE_SYSTEM_PROMPT.lower())
        self.assertNotIn("mjo", build_chat_system_prompt("programming").lower())
        ents = extract_named_entities("Open Chrome and play a video from MJO YouTube channel")
        self.assertIn("MJO", [e.raw_text for e in ents])


class TestP1ContextIsolationAndTopicResolution(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile

        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self._tmpdir.name) / "test_aria.db"
        self.db = AriaDatabase(db_path=self.db_path)

    def tearDown(self) -> None:
        import gc

        self.db = None  # type: ignore[assignment]
        gc.collect()
        self._tmpdir.cleanup()

    def test_memory_retrieval_filters_stopwords_and_enforces_relevance_threshold(self) -> None:
        self.db.add_memory(
            "climate_note",
            "Madden-Julian Oscillation (MJO) drives tropical monsoon language and intraseasonal rainfall.",
            category="fact",
        )
        self.db.add_memory(
            "c_dsa_style",
            "Prefer clean C99 structs with iterative stack traversal for binary trees in DSA.",
            category="preference",
        )

        # Generic stopword-laden query must NOT pull random memories via weak tokens
        self.assertEqual(self.db.search_relevant_context("what could you please explain about this way most"), [])

        # Relevant query ranks C/DSA tree memory first and excludes unrelated single-token MJO hit
        hits = self.db.search_relevant_context("Can you teach me the code for traversal of tree in DSA in C language")
        keys = [h["key"] for h in hits]
        self.assertIn("c_dsa_style", keys)
        self.assertNotIn("climate_note", keys)

    def test_failed_and_cancelled_turns_excluded_unless_troubleshooting_and_id_exclusion(self) -> None:
        conv = self.db.create_conversation("DSA Trees")
        cid = conv["id"]

        # Healthy exchange 1 (exact same command as an optional later turn too!)
        u1 = self.db.add_message("user", "Explain AVL rotations", conversation_id=cid, task_id="t1")
        self.db.save_task_record("t1", "Explain AVL rotations", "COMPLETED", conversation_id=cid, final_output="AVL uses LL/RR/LR/RL.")
        self.db.add_message("assistant", "AVL uses LL/RR/LR/RL.", conversation_id=cid, task_id="t1", metadata={"success": True})

        # Failed turn 2 (crashed LLMResponse + MJO failure)
        self.db.add_message("user", "Plot something broken", conversation_id=cid, task_id="t2")
        self.db.save_task_record("t2", "Plot something broken", "FAILED", conversation_id=cid, error="'LLMResponse' object has no attribute 'get'")
        self.db.add_message(
            "assistant",
            "An unexpected error occurred while executing the task: 'LLMResponse' object has no attribute 'get'",
            conversation_id=cid,
            task_id="t2",
            metadata={"success": False, "error": "'LLMResponse' object has no attribute 'get'"},
        )

        # Cancelled turn 3
        self.db.add_message("user", "Open heavy browser", conversation_id=cid, task_id="t3")
        self.db.save_task_record("t3", "Open heavy browser", "CANCELLED", conversation_id=cid)
        self.db.add_message("assistant", "Response stopped by user.", conversation_id=cid, task_id="t3", metadata={"success": False, "cancelled": True})

        # Current turn repeats u1 text — excluding by ID must still keep u1's original healthy exchange!
        u_cur = self.db.add_message("user", "Explain AVL rotations", conversation_id=cid, task_id="t4")

        bundle = self.db.get_context_bundle(
            current_command="Explain AVL rotations",
            conversation_id=cid,
            exclude_message_id=u_cur,
        )
        hist = bundle["history_messages"]
        combined_hist = "\n".join(m["content"] for m in hist)
        self.assertIn("AVL uses LL/RR/LR/RL.", combined_hist)
        self.assertEqual(hist[0]["id"], u1)
        self.assertNotIn("LLMResponse", combined_hist)
        self.assertNotIn("stopped by user", combined_hist)

        # Explicitly asking why it failed surfaces failure context cleanly
        troubleshoot_bundle = self.db.get_context_bundle(
            current_command="Why did that previous task fail?",
            conversation_id=cid,
            exclude_message_id=u_cur,
        )
        troubleshoot_text = "\n".join(m["content"] for m in troubleshoot_bundle["history_messages"])
        self.assertIn("LLMResponse", troubleshoot_text)

    def test_resolve_contextual_topic_never_overwrites_novel_explicit_subject(self) -> None:
        ctx_text = (
            "THREAD HISTORY:\n"
            "USER [Topic: Fourier Series]: Explain Fourier series\n"
            "ASSISTANT: Fourier series decomposes periodic signals into harmonics."
        )
        # Unfamiliar explicit topics NOT in any fixed keyword list MUST NOT be overwritten!
        for new_q in (
            "Draw an interactive graph for ideal gas law",
            "Plot entropy change vs temperature for a Carnot cycle",
            "Create a visualization of Boyle's law pressure against volume",
            "Plot damped Lorenz attractor projection",
        ):
            self.assertEqual(
                resolve_contextual_topic(new_q, ctx_text),
                "",
                f"Overwrote explicit novel topic on {new_q!r}",
            )

        # Genuine anaphoric follow-ups MUST resolve from prior valid topic
        for follow in (
            "Plot that.",
            "yes draw a graph for that",
            "Make the previous graph interactive",
            "Change the frequency",
            "plot a example graph for this stuff",
        ):
            resolved = resolve_contextual_topic(follow, ctx_text)
            self.assertIn("fourier", resolved.lower(), f"Failed to resolve anaphoric follow-up {follow!r}: {resolved!r}")

    def test_structured_messages_passed_to_inference_without_flattening_history(self) -> None:
        from unittest import mock

        conv = self.db.create_conversation("Tree Chat")
        cid = conv["id"]
        self.db.add_message("user", "What is a binary tree?", conversation_id=cid, task_id="t1")
        self.db.save_task_record("t1", "What is a binary tree?", "COMPLETED", conversation_id=cid)
        self.db.add_message("assistant", "A binary tree has nodes with at most two children.", conversation_id=cid, task_id="t1", metadata={"success": True})
        cur_id = self.db.add_message("user", "Can you teach me the code for traversal of tree in DSA in C language?", conversation_id=cid, task_id="t2")

        reg = _make_stub_registry()
        sec = SecurityEngine()
        fake_inf = _SequenceFakeInference(
            chat_responses=[LLMResponse(text="```c\nvoid inorder(struct Node* r){}\n```", model="fake", provider="fake", success=True)]
        )
        orch = Orchestrator(tools=reg, inference_manager=fake_inf, security=sec)

        with mock.patch("core.orchestrator.db", self.db):
            res = orch.execute_command(
                "Can you teach me the code for traversal of tree in DSA in C language?",
                task_id="t2",
                conversation_id=cid,
                current_message_id=cur_id,
            )

        self.assertTrue(res.success, res.error)
        self.assertEqual(len(fake_inf.chat_calls), 1)
        sent = fake_inf.chat_calls[0]
        self.assertIn("messages", sent, f"Expected structured messages call to chat(), got kwargs={list(sent.keys())}")
        msgs = sent["messages"]
        self.assertEqual([m["role"] for m in msgs[-3:]], ["user", "assistant", "user"])
        self.assertEqual(msgs[-1]["content"], "Can you teach me the code for traversal of tree in DSA in C language?")
        self.assertNotIn("THREAD HISTORY:", msgs[-1]["content"])

    def test_pending_clarification_cleared_on_unrelated_greeting_or_new_topic(self) -> None:
        from unittest import mock
        reg = _make_stub_registry()
        sec = SecurityEngine()
        fake_inf = _SequenceFakeInference(
            chat_responses=[
                LLMResponse(text="Hi! How can I help?", model="fake", provider="fake", success=True),
                LLMResponse(text="```c\nvoid inorder(){}\n```", model="fake", provider="fake", success=True),
            ]
        )
        orch = Orchestrator(tools=reg, inference_manager=fake_inf, security=sec)
        pending = {"original_command": "Play music", "choices": ["Spotify", "YouTube"]}

        with mock.patch("core.orchestrator.db", self.db):
            r_hi = orch.execute_command("Hi", pending_clarification=pending)
            self.assertEqual(r_hi.contract["intent"], IntentCategory.GENERAL_CONVERSATION)
            self.assertNotIn("Play music", r_hi.command)

            r_new = orch.execute_command("Teach me C tree traversal code", pending_clarification=pending)
            self.assertEqual(r_new.contract["intent"], IntentCategory.CODE_GENERATION)
            self.assertNotIn("Play music", r_new.command)

            # Actual choice reply still resolves clarification cleanly
            r_choice = orch.execute_command("2", pending_clarification=pending)
            self.assertIn("YouTube", r_choice.command)

    def test_long_mixed_40_turn_conversation_isolation(self) -> None:
        conv = self.db.create_conversation("Long Mixed Session")
        cid = conv["id"]
        for i in range(40):
            tid = f"tmix-{i}"
            self.db.add_message("user", f"Turn {i}: question about topic_{i}", conversation_id=cid, task_id=tid)
            if i % 5 == 0:
                self.db.save_task_record(tid, f"Turn {i}", "FAILED", conversation_id=cid, error="MJO failed error")
                self.db.add_message("assistant", f"An unexpected error occurred on MJO turn {i}", conversation_id=cid, task_id=tid, metadata={"success": False})
            elif i % 7 == 0:
                self.db.save_task_record(tid, f"Turn {i}", "CANCELLED", conversation_id=cid)
                self.db.add_message("assistant", "Response stopped by user.", conversation_id=cid, task_id=tid, metadata={"cancelled": True})
            else:
                self.db.save_task_record(tid, f"Turn {i}", "COMPLETED", conversation_id=cid)
                self.db.add_message("assistant", f"Clean concise answer for topic_{i}.", conversation_id=cid, task_id=tid, metadata={"success": True})

        bundle = self.db.get_context_bundle("Teach me iterative preorder traversal in C", conversation_id=cid)
        hist = bundle["history_messages"]
        self.assertLessEqual(len(hist), 8)
        joined = "\n".join(m["content"] for m in hist)
        self.assertNotIn("unexpected error occurred", joined.lower())
        self.assertNotIn("mjo", joined.lower())
        self.assertNotIn("stopped by user", joined.lower())
        self.assertLessEqual(len(joined), 8000)

    def test_web_app_stream_isolation_guard_present(self) -> None:
        app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("state.activeStreamTaskId !== taskId", app_js)


class TestP2VisualizerAndGeneralizedMathEngine(unittest.TestCase):
    def test_detect_canvas_request_removes_conceptual_topic_shortcuts(self) -> None:
        conceptual_prompts = (
            "Can you create an interactive graph for parabola?",
            "Create an interactive exponential function explorer",
            "Create an interactive normal distribution explorer",
            "Draw an interactive graph for ideal gas law",
            "Illustrate a binary search tree diagram",
            "Create an interactive compound interest calculator",
            "Interactive binary search visualization",
            "Compare stack and queue",
        )
        for q in conceptual_prompts:
            self.assertIsNone(
                detect_canvas_request(q),
                f"Conceptual prompt should route to runtime AI generation, not canned shortcut: {q!r}",
            )

        c_para = build_task_contract("Can you create an interactive graph for parabola?")
        self.assertEqual(c_para.intent, IntentCategory.INTERACTIVE_EXPLANATION)
        self.assertEqual(c_para.allowed_tools, ["visualizer"])
        self.assertEqual(c_para.canvas_hint, {})

        # Legitimate deterministic explicit-formula & Fourier utilities remain active
        ch_expl = detect_canvas_request("plot y = x^3 - 3*x from -3 to 3")
        self.assertIsNotNone(ch_expl)
        self.assertEqual(ch_expl["component"]["type"], "math_graph")

        ch_multi = detect_canvas_request("Plot sin(x) and cos(x) from -6.28 to 6.28")
        self.assertIsNotNone(ch_multi)
        self.assertEqual(len(ch_multi["component"]["data"]["expressions"]), 2)

        ch_fourier = detect_canvas_request("Plot Fourier series of sawtooth wave")
        self.assertIsNotNone(ch_fourier)
        self.assertEqual(ch_fourier["component"]["type"], "math_graph")

    def test_ai_directed_visual_pipeline_generates_and_repairs_novel_explorer(self) -> None:
        from core.canvas_schema import validate_visual_component
        from tools.visualizer import VisualizationTool

        reg = _make_stub_registry()
        # Use real VisualizationTool so schema validation & payload checks are genuine
        vis_tool = VisualizationTool()
        reg._tools["visualizer"].instance = vis_tool
        sec = SecurityEngine()

        bad_spec_json = (
            '{"version": 1, "blocks": [{"type": "interactive_widget", "title": "Ideal Gas Volume vs Temperature", '
            '"data": {"widget_type": "function_explorer", "variable": "T", "expression": "n * R * T / P", '
            '"domain": {"min": 200, "max": 600}, '
            '"parameters": [{"id": "n", "label": "Moles", "default": 1.0, "min": 0.5, "max": 5.0, "step": 0.5}, '
            '{"id": "P", "label": "Pressure", "default": 101.325, "min": 20.0, "max": 400.0, "step": 10.0}]}}]}'
        )
        repaired_spec_json = (
            '{"version": 1, "blocks": [{"type": "interactive_widget", "title": "Ideal Gas Volume vs Temperature", '
            '"data": {"widget_type": "function_explorer", "variable": "T", "x_label": "Temperature (T)", '
            '"y_label": "Volume (V)", "x_unit": "K", "y_unit": "L", "expression": "n * R * T / P", '
            '"constants": {"R": {"value": 8.314, "unit": "kPa*L/(mol*K)"}}, '
            '"domain": {"min": 200, "max": 600}, '
            '"parameters": ['
            '{"id": "n", "label": "Amount (n)", "default": 1.0, "min": 0.5, "max": 5.0, "step": 0.5, "unit": "mol"}, '
            '{"id": "P", "label": "Pressure (P)", "default": 101.325, "min": 20.0, "max": 400.0, "step": 5.0, "unit": "kPa"}'
            '], '
            '"derived_values": [{"label": "Slope dV/dT", "expr": "n * R / P", "unit": "L/K"}], '
            '"selected_points": [{"label": "Standard 273.15 K", "x": 273.15}], '
            '"assumptions": ["Ideal gas approximation"]}}]}'
        )
        fake_inf = _SequenceFakeInference(
            json_responses=[
                LLMResponse(text=bad_spec_json, model="fake", provider="fake", tokens_used=30, success=True),
                LLMResponse(text=repaired_spec_json, model="fake", provider="fake", tokens_used=45, success=True),
            ],
            chat_responses=[
                LLMResponse(text="Rendered V(T) = nRT/P explorer above. Adjust n and P to see volume shift.", model="fake", provider="fake", success=True)
            ],
        )
        orch = Orchestrator(tools=reg, inference_manager=fake_inf, security=sec)
        contract = build_task_contract("Draw an interactive graph for ideal gas law")
        self.assertEqual(contract.canvas_hint, {})
        ctx = _ExecutionContext(
            task_id="t-ai-vis",
            conversation_id="c-ai-vis",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
        )
        res = orch._execute_visual_response_pipeline(
            command="Draw an interactive graph for ideal gas law",
            contract=contract,
            ctx=ctx,
            combined_context="",
            emit=lambda _: None,
            history_messages=[],
        )
        self.assertTrue(res.success, f"Visual pipeline failed: {res.error}")
        self.assertEqual(len(res.components), 1)
        c0 = res.components[0]
        self.assertEqual(c0["data"]["variable"], "T")
        self.assertIn("R", c0["data"]["constants"])
        self.assertEqual(len(c0["data"]["derived_values"]), 1)
        # First call omitted R -> repair prompt MUST carry exact validation error about R
        self.assertGreaterEqual(len(fake_inf.json_calls), 2)
        self.assertIn("R", fake_inf.json_calls[1]["prompt"])
        ok_v, _, err_v = validate_visual_component(c0)
        self.assertTrue(ok_v, err_v)

    def test_safe_math_expression_scinot_precedence_and_arbitrary_variable(self) -> None:
        from core.canvas_schema import SafeMathExpression

        self.assertAlmostEqual(SafeMathExpression("1e-3 * x + 2.5e+2").eval({"x": 1000.0}), 251.0, places=6)
        self.assertAlmostEqual(SafeMathExpression("-x^2").eval({"x": 3.0}), -9.0, places=6)
        self.assertAlmostEqual(SafeMathExpression("(-x)^2").eval({"x": 3.0}), 9.0, places=6)
        self.assertAlmostEqual(SafeMathExpression("2^3^2").eval({}), 512.0, places=6)
        self.assertAlmostEqual(SafeMathExpression("x^-2").eval({"x": 2.0}), 0.25, places=6)

        # Variable T must NOT overwrite parameter n or t!
        expr = SafeMathExpression("n * R * T / P", variable="T", extra_vars={"n", "R", "P"})
        val = expr.eval({"T": 300.0, "n": 2.0, "R": 8.314, "P": 101.325})
        self.assertAlmostEqual(val, 2.0 * 8.314 * 300.0 / 101.325, places=5)

        # Undeclared 'n' when variable='T' MUST raise ValueError (no magic {x,t,n} fallback!)
        with self.assertRaises(ValueError):
            SafeMathExpression("n * T", variable="T")

    def test_schema_validates_all_expressions_constants_and_derived_values(self) -> None:
        from core.canvas_schema import validate_visual_component
        from core.verifier import VerificationEngine

        good_payload = {
            "version": 1,
            "type": "interactive_widget",
            "title": "Isothermal Pressure vs Volume",
            "data": {
                "widget_type": "function_explorer",
                "variable": "V",
                "x_label": "Volume",
                "y_label": "Pressure",
                "x_unit": "L",
                "y_unit": "kPa",
                "expression": "n * R * T / V",
                "expressions": [
                    {"expr": "n * R * T / V", "label": "Ideal Gas P(V)"},
                    {"expr": "0.9 * n * R * T / V", "label": "Real Gas Est."},
                ],
                "constants": {"R": {"value": 8.314, "unit": "kPa*L/(mol*K)"}},
                "parameters": [
                    {"id": "n", "label": "Moles", "default": 1.0, "min": 0.5, "max": 4.0, "step": 0.5, "unit": "mol"},
                    {"id": "T", "label": "Temperature", "default": 300.0, "min": 200.0, "max": 600.0, "step": 10.0, "unit": "K"},
                ],
                "domain": {"min": 1.0, "max": 20.0},
                "derived_values": [{"label": "Work proxy nRT", "expr": "n * R * T", "unit": "kPa*L"}],
                "selected_points": [{"label": "V = 10 L", "x": 10.0}],
                "assumptions": ["Constant temperature"],
            },
        }
        ok, clean, err = validate_visual_component(good_payload)
        self.assertTrue(ok, err)
        self.assertEqual(clean["data"]["variable"], "V")
        self.assertEqual(clean["data"]["x_unit"], "L")
        self.assertEqual(len(clean["data"]["expressions"]), 2)

        # Invalid SECOND expression (expressions[1]) MUST fail schema + verifier!
        bad_second_series = {
            **good_payload,
            "data": {
                **good_payload["data"],
                "expressions": [
                    {"expr": "n * R * T / V", "label": "Valid"},
                    {"expr": "unknown_sym * V", "label": "Broken Second Series"},
                ],
            },
        }
        ok2, _, _ = validate_visual_component(bad_second_series)
        self.assertFalse(ok2, "Validation must check expressions[1], not just expressions[0]")

        vr = VerificationEngine().verify_task(
            "Plot pressure vs volume",
            [{"tool_name": "visualizer", "success": True}],
            contract=build_task_contract("Draw interactive pressure vs volume graph"),
            components=[bad_second_series],
            final_output="Rendered.",
        )
        self.assertFalse(vr.verified, "Verifier must reject broken secondary expression in function_explorer")

        # Invalid derived_values expression MUST fail validation!
        bad_derived = {
            **good_payload,
            "data": {
                **good_payload["data"],
                "derived_values": [{"label": "Bad", "expr": "missing_var * 2"}],
            },
        }
        ok3, _, _ = validate_visual_component(bad_derived)
        self.assertFalse(ok3, "Validation must validate derived_values expressions")

    def test_middle_dot_math_normalization_and_candidate_variable_recovery(self):
        from core.canvas_schema import SafeMathExpression, validate_visual_component

        expr = SafeMathExpression("n·R·T / V", extra_vars={"n", "R", "T"}, variable="V")
        self.assertAlmostEqual(expr.eval_at(2.0, {"n": 1.0, "R": 0.0821, "T": 300.0}), 12.315, places=3)

        # Case 1: '1/V' with stale variable='P' but x_label='Volume (L)' -> recovers cleanly to variable='V'
        raw_swapped_var = {
            "type": "interactive_widget",
            "title": "Inverse Pressure-Volume",
            "data": {
                "widget_type": "function_explorer",
                "variable": "P",
                "x_label": "Volume (L)",
                "y_label": "Pressure (atm)",
                "expression": "k/V",
                "domain": {"min": 0.5, "max": 10.0},
                "parameters": [{"id": "k", "label": "Constant", "default": 5.0, "min": 1.0, "max": 20.0, "step": 0.5}],
                "constants": {"e": {"value": 2.718, "unit": ""}},
            },
        }
        norm1 = Orchestrator._normalize_visual_candidate(raw_swapped_var)
        self.assertEqual(norm1["data"]["variable"], "V")
        self.assertNotIn("e", norm1["data"].get("constants", {}))
        ok1, clean1, err1 = validate_visual_component(norm1)
        self.assertTrue(ok1, f"Expected normalized candidate to validate cleanly, got: {err1}")
        self.assertEqual(clean1["data"]["variable"], "V")

        # Case 2: '1/P' with variable='V', x_label='Volume (L)', y_label='Pressure (atm)'
        # MUST NOT corrupt axis meaning by flipping variable to dependent y-axis symbol 'P'.
        raw_wrong_formula = {
            "type": "interactive_widget",
            "title": "Bad Dependent Formula",
            "data": {
                "widget_type": "function_explorer",
                "variable": "V",
                "x_label": "Volume (L)",
                "y_label": "Pressure (atm)",
                "expression": "1/P",
                "domain": {"min": 0.5, "max": 10.0},
                "parameters": [{"id": "P", "label": "P", "default": 1.0, "min": 0.1, "max": 10.0, "step": 0.1}],
            },
        }
        norm2 = Orchestrator._normalize_visual_candidate(raw_wrong_formula)
        self.assertEqual(norm2["data"]["variable"], "V")
        ok2, _, _ = validate_visual_component(norm2)
        self.assertFalse(ok2, "Must reject wrong dependent variable formula rather than flipping Volume->P")

        # Case 3: x_label symbol accidentally listed inside parameters while variable was wrong
        raw_in_params = {
            "type": "interactive_widget",
            "title": "Volume Listed in Parameters",
            "data": {
                "widget_type": "function_explorer",
                "variable": "P",
                "x_label": "Volume (L)",
                "y_label": "Pressure (atm)",
                "expression": "k/V",
                "domain": {"min": 0.5, "max": 10.0},
                "parameters": [
                    {"id": "V", "label": "Volume", "default": 2.0, "min": 0.5, "max": 10.0, "step": 0.1},
                    {"id": "k", "label": "Constant", "default": 4.0, "min": 0.5, "max": 10.0, "step": 0.1},
                ],
            },
        }
        norm3 = Orchestrator._normalize_visual_candidate(raw_in_params)
        self.assertEqual(norm3["data"]["variable"], "V")
        self.assertEqual([p["id"] for p in norm3["data"]["parameters"]], ["k"])
        ok3, _, err3 = validate_visual_component(norm3)
        self.assertTrue(ok3, f"Expected parameter-promoted candidate to pass: {err3}")

    def test_explicit_new_visual_topic_excludes_prior_artifacts_and_strips_xychart(self):
        from tools.registry import ToolRegistry

        class _FakeInf:
            pass

        orch = Orchestrator.__new__(Orchestrator)
        orch.inference = _FakeInf()
        orch.tools = ToolRegistry()

        prior_ctx = (
            "[RECENT CONVERSATION ARTIFACTS - REFERENCE ONLY]\n"
            "- [component] Boyle's Law: P vs V\n\n"
            "[SAVED PERSONAL MEMORY - REFERENCE ONLY, NON-AUTHORITATIVE]\n"
            "- [preference] units: Prefer SI units"
        )
        prior_hist = [
            {"role": "user", "content": "Create an interactive visualization of Boyle's law pressure vs volume"},
            {"role": "assistant", "content": "## Boyle's Law\nP = k / V"},
        ]

        c_new = build_task_contract("Plot Newton's law of cooling temperature curve interactively")
        self.assertEqual(c_new.resolved_context_topic, "")
        prompt_new = orch._build_visual_schema_prompt(
            "Plot Newton's law of cooling temperature curve interactively",
            c_new,
            c_new.topic or "Newton's law of cooling",
            combined_context=prior_ctx,
            history_messages=prior_hist,
        )
        self.assertIn("PRIMARY REQUEST", prompt_new)
        self.assertNotIn("Boyle's Law", prompt_new)
        self.assertNotIn("RECENT CONVERSATION ARTIFACTS", prompt_new)
        self.assertIn("Prefer SI units", prompt_new)

        c_follow = build_task_contract("yes draw a graph for that", context_text="USER: Explain damped harmonic oscillator")
        self.assertTrue(bool(c_follow.resolved_context_topic))
        prompt_follow = orch._build_visual_schema_prompt(
            "yes draw a graph for that",
            c_follow,
            c_follow.resolved_context_topic,
            combined_context=prior_ctx,
            history_messages=prior_hist,
        )
        self.assertIn("OPTIONAL PRIOR CONTEXT", prompt_follow)

        cleaned = Orchestrator._strip_unrequested_plotting_code(
            "Look at the curve above.\n```mermaid\nxychart-beta\n  title \"Fake\"\n  line \"P = k/V\"\n```\nAll done."
        )
        self.assertNotIn("xychart-beta", cleaned)
        self.assertIn("All done.", cleaned)


if __name__ == "__main__":
    unittest.main()

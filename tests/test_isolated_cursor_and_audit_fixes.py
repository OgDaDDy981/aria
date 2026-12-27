"""Regression tests for ARIA's isolated virtual cursor, minimal in-page approval overlay, and audited benchmark fixes."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock

from core.intent import build_task_contract
from core.orchestrator import Orchestrator
from core.orchestrator_types import _ExecutionContext
from core.recovery import RecoveryEngine, classify_failure
from core.task_graph import decompose_compound_command
from memory.database import db
from safety.security import SecurityEngine
from tools.aria_overlay import (
    OVERLAY_BOOTSTRAP_JS,
    build_move_and_pulse_js,
    build_poll_permission_js,
    build_show_permission_js,
)
from tools.browser_control import BrowserControlTool
from tools.registry import ToolRegistry


def test_overlay_js_is_silent_minimal_and_strips_raw_json_params():
    assert "winsound" not in OVERLAY_BOOTSTRAP_JS.lower()
    assert "audiocontext" not in OVERLAY_BOOTSTRAP_JS.lower()
    assert "outline: 4px" not in OVERLAY_BOOTSTRAP_JS.lower()
    perm_js = build_show_permission_js(
        "abcd1234",
        "Approve browser_control",
        'Click consequential control \'Place Order\' on http://127.0.0.1:5188\n\nParameters: {"action": "click", "element_id": "e12"}',
        "high",
    )
    assert "Parameters:" not in perm_js
    assert "Place Order" in perm_js
    assert "mode: 'closed'" in OVERLAY_BOOTSTRAP_JS
    assert "window.__ariaPermResponses" not in OVERLAY_BOOTSTRAP_JS
    poll_js = build_poll_permission_js("abcd1234")
    assert "__ariaPermResponses" not in poll_js
    assert "resolved:false" in poll_js
    assert "approved:false" in poll_js
    mv_js = build_move_and_pulse_js(240, 180, label="Click 'Play'", bbox=[200, 160, 280, 200], pulse=True)
    assert "moveAndPulse" in mv_js


def test_intent_routing_and_visual_hijack_fixes():
    # NovaCloud Task A: checkout Email field must NOT trigger COMMUNICATION / message_sent
    p_a = (
        "Open http://127.0.0.1:65225/ in the browser, fill Full Name 'Ananya Rao', "
        "Email 'ananya@novacloud.local', Shipping Address '88 MG Road Bengaluru', and Place Order."
    )
    c_a = build_task_contract(p_a)
    assert str(c_a.intent) == "browser_operation", c_a.intent
    assert "message_sent" not in {o.key for o in c_a.required_outcomes}

    # Real email send request MUST still route to communication
    c_real = build_task_contract("Email 'alice@example.com' saying the release is live.")
    assert str(c_real.intent) == "communication", c_real.intent

    # NovaCloud Task D: invite modal Email field must NOT hijack into communication
    p_d = (
        "Open http://127.0.0.1:65225/team, invite a new member using '+ Invite Member' "
        "with Name 'Devika Sen', Email 'devika@novacloud.local', Department 'Security', Role 'Admin'."
    )
    c_d = build_task_contract(p_d)
    assert str(c_d.intent) == "browser_operation", c_d.intent

    # NovaCloud Task E: UI 'slider' on URL must NOT hijack into VISUALIZATION / mathematical_graph
    p_e = (
        "Open http://127.0.0.1:65225/, filter catalog by Category 'Audio', "
        "set Max Price slider to 150 or check 'In stock only', add it to Cart, "
        "then open header 'Alerts' and click 'Mark all read'."
    )
    c_e = build_task_contract(p_e)
    assert str(c_e.intent) == "browser_operation", c_e.intent
    assert c_e.required_visual_deliverables() == []


def test_task_graph_unifies_single_origin_web_and_skips_slow_llm():
    mock_inf = MagicMock()
    p_5 = (
        "Open http://127.0.0.1:54188/, click the header Command Palette search trigger and jump to "
        "'Go to Access Control & API Tokens', click '+ Generate API Token' to mint token 'ci-nightly-auditor' "
        "with expiration '90d' and scopes 'read:clusters' and 'write:deploys', close the secret vault dialog, "
        "open the 'Audit Log' tab, then open header 'Alerts' and click 'Mark all read'."
    )
    sgs = decompose_compound_command(p_5, has_attachments=False, inference=mock_inf)
    assert len(sgs) == 1
    assert sgs[0].domain == "browser_web"
    mock_inf.generate_json.assert_not_called()


def test_unknown_ref_never_poisons_action_ledger():
    assert classify_failure("✗ Unknown ref: e160") == "locator_or_target_missing"
    assert classify_failure("✗ option_not_found: No option matched") == "locator_or_target_missing"
    assert RecoveryEngine._is_potentially_committed_non_idempotent(
        "browser_control",
        {"action": "click", "element_id": "e160"},
        "✗ Unknown ref: e160",
    ) is False


def test_checkbox_checked_diff_prevents_false_dead_click():
    before = {
        "url": "http://127.0.0.1:54188/access",
        "title": "AetherGrid",
        "dialogs": ["Generate"],
        "chat_state": {},
        "visible_lines": [],
        "interactive_elements": [
            {"id": "e170", "role": "checkbox", "name": "read:clusters", "value": "read:clusters", "checked": True, "aria_state": "checked=true", "enabled": True, "in_dialog": True},
        ],
    }
    after = {
        **before,
        "interactive_elements": [
            {"id": "e170", "role": "checkbox", "name": "read:clusters", "value": "read:clusters", "checked": False, "aria_state": "checked=false", "enabled": True, "in_dialog": True},
        ],
    }
    diff = BrowserControlTool._compute_observation_diff(before, after)
    assert diff["state_changed"] is True
    assert "[CHECKED]" in BrowserControlTool._format_el_line(before["interactive_elements"][0])
    assert "[UNCHECKED]" in BrowserControlTool._format_el_line(after["interactive_elements"][0])


def test_isolated_mode_default_and_explicit_error_not_swallowed():
    prev = db.get_pref("control_mode", "isolated")
    try:
        db.set_pref("control_mode", "isolated")
        reg = ToolRegistry()
        orch = Orchestrator(reg, MagicMock(), SecurityEngine())
        c = build_task_contract("Open http://127.0.0.1:54188/clusters and click 'Scale'")
        ctx = _ExecutionContext(
            task_id="t1",
            conversation_id="c1",
            cancel_event=threading.Event(),
            pause_event=threading.Event(),
            contract=c,
        )
        meta = orch._build_trusted_meta(ctx)
        assert meta["execution_mode"] == "isolated"
        assert meta["allow_physical_input"] is False
        assert meta["default_headless"] is False

        # Even if step 1 succeeded, explicit_error must force success=False
        steps = [{"step_number": 1, "tool_name": "browser_control", "success": True, "params": {"action": "navigate"}, "data": {"url": "http://127.0.0.1:54188/clusters", "status": 200, "evidence_level": "observed"}, "output": "OK"}]
        res = orch._finalize_result(
            "Open http://127.0.0.1:54188/clusters",
            ctx,
            steps,
            "Stopped after 3 consecutive actions produced zero state change.",
            emit=lambda _e: None,
            explicit_error="Stopped after 3 consecutive actions produced zero state change.",
        )
        assert res.success is False
        assert res.partial_success is True
    finally:
        db.set_pref("control_mode", prev)

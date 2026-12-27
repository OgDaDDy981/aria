from __future__ import annotations

import functools
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time
from unittest.mock import MagicMock, patch

from core.intent_contract import build_task_contract
from core.intent_routing import RouteConfidence
from core.verifier import VerificationEngine
from tools.aria_overlay import build_init_overlay_js
from tools.browser_control import BrowserControlTool, sanitize_loopback_cdp_url


class _FormHandler(BaseHTTPRequestHandler):
    def log_message(self, *args, **kwargs):
        return

    def do_GET(self):
        html = """<!doctype html><html><body>
        <h1>Phase 1 Form Test</h1>
        <label for="f-name">Full Name</label><input id="f-name" type="text" />
        <label for="f-role">Role</label>
        <select id="f-role">
          <option value="viewer">Viewer</option>
          <option value="editor">Editor Pro</option>
          <option value="admin">Admin</option>
        </select>
        <label><input id="f-agree" type="checkbox" /> Verify metrics</label>
        <button id="f-submit" type="button" onclick="document.getElementById('out').textContent = document.getElementById('f-name').value + '|' + document.getElementById('f-role').value + '|' + document.getElementById('f-agree').checked">Submit</button>
        <div id="out"></div>
        </body></html>""".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html)))
        self.end_headers()
        self.wfile.write(html)


def test_tier1_intent_fast_path_skips_llm_on_all_web_workflows():
    mock_inf = MagicMock()
    prompts = [
        "Open http://127.0.0.1:55574/ in the browser, open Quick View on 'SSD', open the Cart drawer, fill Full Name 'Ananya Rao', Email 'ananya@novacloud.local', and Place Order.",
        "Open http://127.0.0.1:55574/support, filter Priority 'High', click '+ New Support Ticket', fill Subject 'NVMe' and submit it.",
        "Open http://127.0.0.1:55574/team, change Maya's role dropdown, invite a member using '+ Invite Member' with Name 'Devika Sen', Email 'devika@novacloud.local', and activate Kabir Joshi.",
        "Open http://127.0.0.1:55574/, filter Audio, add mic to Cart, then open header 'Alerts' and click 'Mark all read'.",
        "Open http://127.0.0.1:57832/clusters, click '+ Provision Cluster', enable Multi-AZ Failover, enable Guardrails, and click 'Launch Cluster'.",
        "Open http://127.0.0.1:57832/finops, click 'Apply Savings', apply credit 'CLOUD20', open 'Edit GPU Budget Cap', update to 11000 and save.",
        "Open http://127.0.0.1:57832/, click Command Palette, open the 'Audit Log' tab, open header 'Alerts' and click 'Mark all read'.",
    ]
    for p in prompts:
        c = build_task_contract(p, inference_manager=mock_inf)
        assert c.route_confidence == RouteConfidence.HIGH_DETERMINISTIC, (p, c.route_confidence)
        assert str(c.intent) == "browser_operation", (p, c.intent)
        assert "browser_control" in c.allowed_tools
    mock_inf.generate_json.assert_not_called()

    # Hybrid web + OS app command must NOT bypass LLM/compound check
    c_hyb = build_task_contract("Open http://127.0.0.1:55574/ and open Notepad to paste the summary.", inference_manager=None)
    assert c_hyb.route_confidence != RouteConfidence.HIGH_DETERMINISTIC or str(c_hyb.intent) == "combined_workflow"


def test_playwright_batch_form_smart_select_and_safety():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FormHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    bc = BrowserControlTool()
    try:
        nav = bc.execute({"action": "navigate", "url": f"http://127.0.0.1:{port}/", "headless": True})
        assert nav.success, nav.error
        assert nav.data.get("browser_channel") in ("chrome", "msedge", "bundled")
        els = nav.data.get("interactive_elements") or []
        by_role = {}
        for el in els:
            by_role.setdefault(el.get("role"), []).append(el)
        txt_ref = by_role["textbox"][0]["id"]
        sel_el = by_role["combobox"][0]
        assert "Editor Pro" in (sel_el.get("options") or [])
        chk_el = by_role["checkbox"][0]
        assert chk_el.get("checked") is False
        btn_ref = by_role["button"][0]["id"]

        # Unsafe click inside batch must be rejected cleanly
        bad = bc.execute({"action": "batch", "steps": [{"action": "click", "ref": btn_ref}]})
        assert not bad.success
        assert "rejected unsafe action" in bad.error.lower()

        # Safe batch fills textbox + selects by case-insensitive label + checks checkbox in ONE turn
        b_res = bc.execute({
            "action": "batch",
            "steps": [
                {"action": "fill", "ref": txt_ref, "value": "Ananya Rao"},
                {"action": "select_option", "ref": sel_el["id"], "value": "editor pro"},
                {"action": "check", "ref": chk_el["id"]},
            ],
        })
        assert b_res.success, b_res.error
        assert len(b_res.data.get("batch_results") or []) == 3
        post_els = b_res.data.get("interactive_elements") or []
        post_chk = next(e for e in post_els if e.get("role") == "checkbox")
        assert post_chk.get("checked") is True

        # Clicking submit proves real DOM values took effect AND existing refs stay stable (never renumbered)
        clk = bc.execute({"action": "click", "ref": btn_ref})
        assert clk.success, clk.error
        assert "Ananya Rao|editor|true" in clk.output
        post_clk_els = clk.data.get("interactive_elements") or []
        post_btn = next(e for e in post_clk_els if e.get("role") == "button")
        assert post_btn["id"] == btn_ref, f"Ref shifted from {btn_ref} to {post_btn['id']}"
    finally:
        bc.shutdown_all_browsers()
        srv.shutdown()
        srv.server_close()


def test_overlay_init_and_push_callback():
    init_js = build_init_overlay_js()
    assert "ariaOverlayPush" in init_js
    assert "DOMContentLoaded" in init_js
    bc = BrowserControlTool()
    seen = []
    bc.set_overlay_callback(lambda payload: seen.append(payload))
    bc._handle_overlay_push({"type": "permission", "id": "p1", "approved": True})
    # Security invariant: untrusted page JS must NOT be allowed to self-approve HITL permissions
    assert seen == []
    polled = bc.poll_in_page_permission("p1")
    assert polled == {"resolved": False, "approved": False}
    assert sanitize_loopback_cdp_url("http://127.0.0.1:9222") == "http://127.0.0.1:9222"
    assert sanitize_loopback_cdp_url("http://evil.example.com:9222") == ""


def test_inference_locked_ctx_skips_sync_gpu_poll_and_caches_online():
    from models.inference_manager import InferenceManager
    im = InferenceManager()
    try:
        with patch("models.inference_manager.hardware_monitor.get_live_metrics") as mock_metrics:
            eff, cfg, reason = im.get_profile_config(task_demand="heavy", ctx_override=8192)
            mock_metrics.assert_not_called()
            assert cfg["num_ctx"] == 8192
            assert "locked" in reason

        im._cached_online = True
        im._cached_online_ts = time.time()
        with patch("models.inference_manager.OllamaClient.is_service_online") as mock_online:
            res = im.ensure_ollama_running()
            mock_online.assert_not_called()
            assert res.get("ready") is True and res.get("cached") is True
    finally:
        im.shutdown()


def test_verifier_accepts_media_time_progression_across_observations():
    ve = VerificationEngine()
    ctr = build_task_contract("Open http://127.0.0.1:55574/media, play the video and verify playback advances.")
    steps = [
        {
            "step_number": 1,
            "tool_name": "browser_control",
            "params": {"action": "navigate", "url": "http://127.0.0.1:55574/media"},
            "success": True,
            "data": {"url": "http://127.0.0.1:55574/media", "media_state": {"has_media": True, "paused": False, "current_time": 1.2}},
        },
        {
            "step_number": 2,
            "tool_name": "browser_control",
            "params": {"action": "click", "ref": "e12"},
            "success": True,
            "data": {"url": "http://127.0.0.1:55574/media", "media_state": {"has_media": True, "paused": False, "current_time": 4.8}},
        },
    ]
    rep = ve.verify_task(ctr.raw_command, steps, contract=ctr)
    assert rep.verified, rep.summary

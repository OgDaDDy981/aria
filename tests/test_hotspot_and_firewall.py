"""
Bounded Verification Suite (4 Focused Tests) for Phone Hotspot, Bind Host & Firewall Diagnostics.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server as srv_mod
from memory.database import AriaDatabase
from safety.companion_auth import (
    SESSION_COOKIE_NAME,
    CompanionAuthManager,
    check_companion_firewall_and_binding,
    resolve_companion_endpoints,
)


_NETSH_PUBLIC_BLOCKED = """
Public Profile Settings:
----------------------------------------------------------------------
State                                 ON
Firewall Policy                       BlockInbound,AllowOutbound
Ok.
"""

_NETSH_NO_PORT_RULE = """
Rule Name:                            Other Service
Enabled:                              Yes
Direction:                            In
Profiles:                             Private
Action:                               Allow
Protocol:                             TCP
LocalPort:                            9999
"""

_NETSH_ALLOW_5050_PUBLIC = """
Rule Name:                            ARIA Mobile Companion 5050
Enabled:                              Yes
Direction:                            In
Profiles:                             Public
Action:                               Allow
Protocol:                             TCP
LocalPort:                            5050
"""


class TestHotspotAndFirewall(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.td.name) / "hotspot.db"
        self.test_db = AriaDatabase(self.db_path)
        self.auth_mgr = CompanionAuthManager()
        self.client = srv_mod.app.test_client()

    def tearDown(self) -> None:
        self.td.cleanup()

    def test_1_bind_host_selection_for_hotspot_vs_tailscale_only(self) -> None:
        # 1. Companion off -> strictly 127.0.0.1
        self.assertEqual(srv_mod.resolve_desired_bind_host({"remote_access_enabled": False, "companion_same_network": True}), "127.0.0.1")
        # 2. Companion on + Same-Network Access off (Tailscale-only) -> strictly 127.0.0.1
        self.assertEqual(srv_mod.resolve_desired_bind_host({"remote_access_enabled": True, "companion_same_network": False}), "127.0.0.1")
        # 3. Companion on + Same-Network Access on (Phone Hotspot / Home Wi-Fi) -> 0.0.0.0
        self.assertEqual(srv_mod.resolve_desired_bind_host({"remote_access_enabled": True, "companion_same_network": True}), "0.0.0.0")

    def test_2_dynamic_hotspot_ip_refresh_and_tailscale_upgrade(self) -> None:
        ts_off = {"installed": False, "online": False, "serve_active": False, "dns_name": "", "https_url": "", "serve_command": "tailscale serve --bg 5050"}
        ts_ready = {"installed": True, "online": True, "serve_active": True, "dns_name": "aria-laptop.tail.ts.net", "https_url": "https://aria-laptop.tail.ts.net", "serve_command": "tailscale serve --bg 5050"}

        with (
            patch.object(srv_mod, "db", self.test_db),
            patch("safety.companion_auth.companion_auth", self.auth_mgr),
        ):
            self.test_db.update_prefs({"remote_access_enabled": True, "companion_same_network": True})

            # Step A: Home Wi-Fi IP
            with (
                patch("safety.companion_auth.detect_tailscale_companion_info", return_value=ts_off),
                patch("safety.companion_auth.detect_lan_ipv4", return_value="192.168.1.25"),
            ):
                r_wifi = self.client.post("/api/companion/pair/create", json={}, environ_base={"REMOTE_ADDR": "127.0.0.1"}).get_json()
                self.assertTrue(r_wifi["pair_url"].startswith("http://192.168.1.25:5050/pair?code="))
                self.assertIn("Phone Hotspot or Home Wi-Fi", r_wifi["network_note"])
                self.assertNotIn("127.0.0.1", r_wifi["pair_url"])

            # Step B: Laptop switches to Phone Hotspot IP (dynamic IP change)
            with (
                patch("safety.companion_auth.detect_tailscale_companion_info", return_value=ts_off),
                patch("safety.companion_auth.detect_lan_ipv4", return_value="172.20.10.2"),
            ):
                r_info = self.client.get("/api/companion/info", environ_base={"REMOTE_ADDR": "127.0.0.1"}).get_json()
                self.assertEqual(r_info["preferred_base_url"], "http://172.20.10.2:5050")
                r_hs = self.client.post("/api/companion/pair/create", json={}, environ_base={"REMOTE_ADDR": "127.0.0.1"}).get_json()
                self.assertTrue(r_hs["pair_url"].startswith("http://172.20.10.2:5050/pair?code="))
                self.assertNotIn("192.168.1.25", r_hs["pair_url"])

            # Step C: Tailscale Serve becomes active -> switches immediately to permanent HTTPS URL
            with (
                patch("safety.companion_auth.detect_tailscale_companion_info", return_value=ts_ready),
                patch("safety.companion_auth.detect_lan_ipv4", return_value="172.20.10.2"),
            ):
                ep = resolve_companion_endpoints(5050, same_network=True)
                self.assertEqual(ep["active_transport"], "tailscale")
                self.assertEqual(ep["preferred_base_url"], "https://aria-laptop.tail.ts.net")

    def test_3_windows_firewall_self_check_blocked_vs_reachable(self) -> None:
        def _blocked_runner(args: list[str]) -> str:
            return _NETSH_PUBLIC_BLOCKED if "currentprofile" in args else _NETSH_NO_PORT_RULE

        def _allowed_runner(args: list[str]) -> str:
            return _NETSH_PUBLIC_BLOCKED if "currentprofile" in args else _NETSH_ALLOW_5050_PUBLIC

        blocked = check_companion_firewall_and_binding(
            port=5050,
            listener_host="0.0.0.0",
            expected_host="0.0.0.0",
            same_network=True,
            remote_enabled=True,
            tailscale_serve_active=False,
            force_refresh=True,
            netsh_runner=_blocked_runner,
        )
        self.assertEqual(blocked["status"], "firewall_blocked")
        self.assertEqual(blocked["network_profile"], "Public")
        self.assertFalse(blocked["port_allowed"])
        self.assertIn("localport=5050", blocked["fix_command"])

        allowed = check_companion_firewall_and_binding(
            port=5050,
            listener_host="0.0.0.0",
            expected_host="0.0.0.0",
            same_network=True,
            remote_enabled=True,
            tailscale_serve_active=False,
            force_refresh=True,
            netsh_runner=_allowed_runner,
        )
        self.assertEqual(allowed["status"], "ok")
        self.assertTrue(allowed["port_allowed"])

        ts_only = check_companion_firewall_and_binding(
            port=5050,
            listener_host="127.0.0.1",
            expected_host="127.0.0.1",
            same_network=False,
            remote_enabled=True,
            tailscale_serve_active=True,
        )
        self.assertEqual(ts_only["status"], "ok")

    def test_4_hotspot_zero_exposure_auth_and_paired_session(self) -> None:
        with (
            patch.object(srv_mod, "db", self.test_db),
            patch("safety.companion_auth.companion_auth", self.auth_mgr),
        ):
            self.test_db.update_prefs({"remote_access_enabled": True, "companion_same_network": True})

            # Unpaired phone over hotspot (172.20.10.5) MUST be rejected across all protected routes
            for m, path in (
                ("GET", "/api/conversations"),
                ("POST", "/api/chat"),
                ("POST", "/api/attachments"),
                ("GET", "/api/companion/screen_peek"),
            ):
                r = (self.client.get if m == "GET" else self.client.post)(path, environ_base={"REMOTE_ADDR": "172.20.10.5"})
                self.assertEqual(r.status_code, 401, f"Unpaired hotspot call should fail 401 on {m} {path}")

            # One-scan /pair over hotspot establishes persistent cookie session cleanly
            ch = self.auth_mgr.create_pairing_challenge("http://172.20.10.2:5050")
            r_pair = self.client.get(
                f"/pair?code={ch['code']}",
                environ_base={"REMOTE_ADDR": "172.20.10.5"},
                headers={"User-Agent": "Mozilla/5.0 (iPhone)"},
            )
            self.assertEqual(r_pair.status_code, 302)
            self.assertIsNotNone(self.client.get_cookie(SESSION_COOKIE_NAME))

            r_ok = self.client.get("/api/conversations", environ_base={"REMOTE_ADDR": "172.20.10.5"})
            self.assertEqual(r_ok.status_code, 200)


if __name__ == "__main__":
    unittest.main()

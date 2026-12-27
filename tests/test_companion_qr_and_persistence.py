"""
Bounded Verification Suite (5 Focused Tests) for Mobile Companion QR & Session Persistence Fixes.
Covers:
  1. Real ISO/IEC 18004 QR validity, >=4-module white quiet zone, #000000/#FFFFFF contrast in Obsidian theme,
     reachable URL encoding (Tailscale & LAN fallback), and full pixel-grid decoding back to exact URL.
  2. One-scan /pair?code=... auto-redemption -> long-lived HttpOnly cookie + API/SSE auth + spent code protection.
  3. Session persistence across full DB + CompanionAuthManager restarts and Wi-Fi-to-5G IP changes.
  4. Explicit mobile Log Out & laptop Revoke / Revoke All immediate invalidation.
  5. Strict zero-exposure security boundaries & secret redaction preserved.
"""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server as srv_mod
from memory.database import AriaDatabase
from safety.companion_auth import (
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    CompanionAuthManager,
    generate_pairing_qr_png,
)
from safety.secrets import redact_secrets


def _decode_iso_qr_byte_mode_from_matrix(mat: list[list[bool]]) -> str:
    """
    Independent ISO/IEC 18004 Version 1-9 Byte-mode bitstream decoder (zero shared encoder logic).
    Extracts format bits (15-bit BCH XOR 0b101010000010010), applies data mask, walks 2-column
    zig-zag scan skipping finder/timing/format/alignment regions, and reads Byte payload (`0100`).
    """
    n = len(mat)
    assert n >= 21 and (n - 17) % 4 == 0, f"Invalid QR size {n}x{n}"
    version = (n - 17) // 4

    # Read 15 format bits along top-left finder edges in (row, col) order: MSB at (8,0)..(8,8), up (7,8)..(0,8)
    fmt_coords = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    fmt_raw = 0
    for r, c in fmt_coords:
        fmt_raw = (fmt_raw << 1) | (1 if mat[r][c] else 0)
    fmt = fmt_raw ^ 0b101010000010010
    ec_level_bits = (fmt >> 13) & 0b11
    assert ec_level_bits in (0b00, 0b11), f"Expected M (00) or Q (11) ECC, got {bin(ec_level_bits)}"
    ec_char = {0b01: "L", 0b00: "M", 0b11: "Q", 0b10: "H"}[ec_level_bits]
    mask_id = (fmt >> 10) & 0b111

    def _mask(r: int, c: int) -> bool:
        if mask_id == 0:
            return (r + c) % 2 == 0
        if mask_id == 1:
            return r % 2 == 0
        if mask_id == 2:
            return c % 3 == 0
        if mask_id == 3:
            return (r + c) % 3 == 0
        if mask_id == 4:
            return ((r // 2) + (c // 3)) % 2 == 0
        if mask_id == 5:
            return ((r * c) % 2) + ((r * c) % 3) == 0
        if mask_id == 6:
            return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
        return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0

    # Build function-module mask for Versions 1..9
    reserved = [[False] * n for _ in range(n)]
    for ox, oy in ((0, 0), (n - 7, 0), (0, n - 7)):
        for dy in range(-1, 8):
            for dx in range(-1, 8):
                if 0 <= oy + dy < n and 0 <= ox + dx < n:
                    reserved[oy + dy][ox + dx] = True
    for i in range(n):
        reserved[6][i] = True
        reserved[i][6] = True
    reserved[n - 8][8] = True
    for r in range(9):
        reserved[r][8] = True
        reserved[8][r] = True
    for r in range(n - 7, n):
        reserved[r][8] = True
    for c in range(n - 8, n):
        reserved[8][c] = True
    if version >= 2:
        centers = {2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34]}.get(version, [6, 26])
        for ay in centers:
            for ax in centers:
                if not reserved[ay][ax]:
                    for dy in range(-2, 3):
                        for dx in range(-2, 3):
                            reserved[ay + dy][ax + dx] = True

    bits: list[int] = []
    col = n - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(n - 1, -1, -1) if upward else range(n)
        for r in rows:
            for c in (col, col - 1):
                if not reserved[r][c]:
                    val = mat[r][c] ^ _mask(r, c)
                    bits.append(1 if val else 0)
        upward = not upward
        col -= 2

    # Group into 8-bit codewords and de-interleave ISO/IEC 18004 Table 9 data blocks
    raw_cws = [
        sum(bits[i + j] << (7 - j) for j in range(8))
        for i in range(0, len(bits) - (len(bits) % 8), 8)
    ]
    # Data block counts (g1_blocks, g1_len, g2_blocks, g2_len) per (version, ec_char)
    block_spec = {
        (1, "Q"): (1, 13, 0, 0),
        (2, "Q"): (1, 22, 0, 0),
        (3, "Q"): (2, 17, 0, 0),
        (4, "Q"): (2, 24, 0, 0),
        (5, "Q"): (2, 15, 2, 16),
        (6, "Q"): (4, 19, 0, 0),
        (4, "M"): (2, 32, 0, 0),
    }.get((version, ec_char))
    if block_spec:
        g1, l1, g2, l2 = block_spec
        total_blocks = g1 + g2
        blocks: list[list[int]] = [[] for _ in range(total_blocks)]
        idx = 0
        max_len = max(l1, l2)
        for row_i in range(max_len):
            for b_i in range(total_blocks):
                blen = l1 if b_i < g1 else l2
                if row_i < blen and idx < len(raw_cws):
                    blocks[b_i].append(raw_cws[idx])
                    idx += 1
        data_cws = [cw for blk in blocks for cw in blk]
        data_bits = [(cw >> (7 - j)) & 1 for cw in data_cws for j in range(8)]
    else:
        data_bits = bits

    def _read_int(pos: int, width: int) -> tuple[int, int]:
        v = 0
        for i in range(width):
            v = (v << 1) | data_bits[pos + i]
        return v, pos + width

    mode, p = _read_int(0, 4)
    assert mode == 0b0100, f"Expected Byte mode (0100), got {bin(mode)}"
    count_bits = 8 if version <= 9 else 16
    byte_len, p = _read_int(p, count_bits)
    out = bytearray()
    for _ in range(byte_len):
        b, p = _read_int(p, 8)
        out.append(b)
    return out.decode("utf-8")


class TestCompanionQRAndPersistence(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.td.name) / "companion_fix.db"
        self.test_db = AriaDatabase(self.db_path)
        self.auth_mgr = CompanionAuthManager()
        self.client = srv_mod.app.test_client()

    def tearDown(self) -> None:
        self.td.cleanup()

    def test_1_real_iso_qr_validity_theme_contrast_and_reachable_url(self) -> None:
        fake_ep_lan = {
            "tailscale": {"installed": False, "online": False, "dns_name": "", "https_url": "", "serve_command": "tailscale serve --bg 5050"},
            "lan_ip": "192.168.1.42",
            "lan_url": "http://192.168.1.42:5050",
            "tailscale_url": "",
            "preferred_base_url": "http://192.168.1.42:5050",
            "active_transport": "lan",
            "network_note": "Home Wi-Fi only (http://192.168.1.42:5050). Same Wi-Fi network required; run `tailscale serve --bg 5050` with Tailscale to reach ARIA from anywhere.",
        }
        with (
            patch.object(srv_mod, "db", self.test_db),
            patch("safety.companion_auth.companion_auth", self.auth_mgr),
            patch("safety.companion_auth.resolve_companion_endpoints", return_value=fake_ep_lan),
        ):
            res = self.client.post(
                "/api/companion/pair/create",
                json={"device_label": "Pixel Test"},
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            pair_url = data["pair_url"]
            qr_svg = data["qr_svg"]

            # Never localhost/127.0.0.1 when LAN or Tailscale exists, and uses one-scan /pair?code=
            self.assertTrue(pair_url.startswith("http://192.168.1.42:5050/pair?code="), pair_url)
            self.assertIn("Home Wi-Fi", data["network_note"])
            self.assertIn("Tailscale", data["network_note"])
            self.assertIn('viewBox="0 0 ', qr_svg)
            self.assertIn('width="240"', qr_svg)
            self.assertIn('fill="#FFFFFF"', qr_svg)
            self.assertIn('stroke="#000000"', qr_svg)

            # Verify PNG pixels (scale=8, border=4 -> 4-module solid white border on all 4 sides + decodes exact URL)
            png_bytes = generate_pairing_qr_png(pair_url)
            im = Image.open(io.BytesIO(png_bytes)).convert("RGB")
            scale = 8
            mods = im.width // scale
            self.assertEqual(im.width, im.height)
            self.assertGreaterEqual(im.width, 220)
            # Check exact pure white & pure black module palette and 4-module quiet zone on all edges
            for r in range(mods):
                for c in range(mods):
                    px = im.getpixel((c * scale + scale // 2, r * scale + scale // 2))
                    if r < 4 or r >= mods - 4 or c < 4 or c >= mods - 4:
                        self.assertEqual(px, (255, 255, 255), f"Quiet zone contaminated at ({r},{c}): {px}")
                    else:
                        self.assertIn(px, ((0, 0, 0), (255, 255, 255)))
            inner = [
                [im.getpixel((c * scale + scale // 2, r * scale + scale // 2)) == (0, 0, 0) for c in range(4, mods - 4)]
                for r in range(4, mods - 4)
            ]
            decoded = _decode_iso_qr_byte_mode_from_matrix(inner)
            self.assertEqual(decoded, pair_url)

            # Verify Chromium DOM rendering in Obsidian Dark mode: >=220x220 CSS px, zero filter inversion
            from playwright.sync_api import sync_playwright

            css_frag = ".companion-qr-box" + Path(ROOT / "web" / "style.css").read_text(encoding="utf-8").split(".companion-qr-box", 1)[1].split(".mobile-sticky-stop", 1)[0]
            html = (
                f"<!doctype html><html data-theme='obsidian'><head><style>"
                f"body{{background:#141614;color:#e9e5db;padding:24px}}{css_frag}"
                f"</style></head><body>"
                f"<div class='companion-qr-box'><div class='companion-qr-svg'>{qr_svg}</div></div>"
                f"</body></html>"
            )
            with sync_playwright() as p:
                from core.studio_pdf import launch_headless_chromium
                browser = launch_headless_chromium(p)
                try:
                    page = browser.new_page(viewport={"width": 600, "height": 500})
                    page.set_content(html)
                    metrics = page.evaluate(
                        """() => {
                          const wrap = document.querySelector('.companion-qr-svg');
                          const svg = wrap.querySelector('svg');
                          const r = svg.getBoundingClientRect();
                          const cs = getComputedStyle(svg);
                          const ws = getComputedStyle(wrap);
                          return { w: r.width, h: r.height, filter: cs.filter, bg: ws.backgroundColor };
                        }"""
                    )
                    self.assertGreaterEqual(metrics["w"], 220)
                    self.assertGreaterEqual(metrics["h"], 220)
                    self.assertEqual(metrics["filter"], "none")
                    self.assertEqual(metrics["bg"], "rgb(255, 255, 255)")
                finally:
                    browser.close()

    def test_2_one_scan_pairing_persistent_cookie_and_sse_auth(self) -> None:
        with (
            patch.object(srv_mod, "db", self.test_db),
            patch("safety.companion_auth.companion_auth", self.auth_mgr),
        ):
            self.test_db.update_prefs({"remote_access_enabled": True})
            ch = self.auth_mgr.create_pairing_challenge("https://laptop.tailnet.ts.net")
            code = ch["code"]

            # Browser prefetch HEAD must NOT burn the one-time pairing code
            r_head = self.client.head(
                f"/pair?code={code}",
                environ_base={"REMOTE_ADDR": "100.64.0.15"},
                headers={"Tailscale-User-Login": "owner@example", "X-Forwarded-Proto": "https"},
            )
            self.assertEqual(r_head.status_code, 204)

            # Single real camera GET scan redeems code -> persistent HttpOnly cookie -> redirects cleanly to /?paired=1
            r_scan = self.client.get(
                f"/pair?code={code}",
                environ_base={"REMOTE_ADDR": "100.64.0.15"},
                headers={"Tailscale-User-Login": "owner@example", "X-Forwarded-Proto": "https", "User-Agent": "Mozilla/5.0 (iPhone)"},
            )
            self.assertEqual(r_scan.status_code, 302)
            self.assertTrue(r_scan.headers["Location"].endswith("/?paired=1"))
            set_cookie = "\n".join(r_scan.headers.getlist("Set-Cookie"))
            self.assertIn(f"{SESSION_COOKIE_NAME}=", set_cookie)
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn(f"Max-Age={SESSION_MAX_AGE_SECONDS}", set_cookie)
            self.assertIn("Path=/", set_cookie)
            self.assertIn("Secure", set_cookie)

            # Second reuse of same QR code fails (redirects to expired notice or 401 JSON)
            r_reuse = self.client.get(
                f"/pair?code={code}",
                environ_base={"REMOTE_ADDR": "100.64.0.99"},
                headers={"Accept": "application/json"},
            )
            self.assertEqual(r_reuse.status_code, 401)

            # Same phone now authenticates API + SSE automatically via its persistent cookie (no code needed!)
            r_sess = self.client.get(
                "/api/companion/session",
                environ_base={"REMOTE_ADDR": "100.64.0.15"},
                headers={"Tailscale-User-Login": "owner@example"},
            )
            self.assertEqual(r_sess.status_code, 200)
            sdata = r_sess.get_json()
            self.assertTrue(sdata["authenticated"])
            self.assertEqual(sdata["device"]["device_name"], "iPhone")

            r_conv = self.client.get(
                "/api/conversations",
                environ_base={"REMOTE_ADDR": "100.64.0.15"},
                headers={"Tailscale-User-Login": "owner@example"},
            )
            self.assertEqual(r_conv.status_code, 200)

    def test_3_session_survives_server_restart_and_ip_change(self) -> None:
        with (
            patch.object(srv_mod, "db", self.test_db),
            patch("safety.companion_auth.companion_auth", self.auth_mgr),
        ):
            self.test_db.update_prefs({"remote_access_enabled": True})
            ch = self.auth_mgr.create_pairing_challenge("https://laptop.tailnet.ts.net")
            r_scan = self.client.get(
                f"/pair?code={ch['code']}",
                environ_base={"REMOTE_ADDR": "192.168.1.55"},
                headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8)"},
            )
            self.assertEqual(r_scan.status_code, 302)

        # Simulate FULL laptop reboot / ARIA process restart: fresh DB handle + fresh CompanionAuthManager + fresh test client
        fresh_db = AriaDatabase(self.db_path)
        fresh_auth = CompanionAuthManager()
        # Preserve cookies from phone browser across restart + change IP from home Wi-Fi (192.168.1.55) to 5G (172.20.10.4)
        phone_cookies = self.client.get_cookie(SESSION_COOKIE_NAME)
        self.assertIsNotNone(phone_cookies)
        new_client = srv_mod.app.test_client()
        new_client.set_cookie(SESSION_COOKIE_NAME, phone_cookies.value)

        with (
            patch.object(srv_mod, "db", fresh_db),
            patch("safety.companion_auth.companion_auth", fresh_auth),
        ):
            # Even with a stale bogus localStorage Bearer token AND completely different IP, valid HttpOnly cookie succeeds!
            r_ok = new_client.get(
                "/api/status",
                environ_base={"REMOTE_ADDR": "172.20.10.4"},
                headers={"Authorization": "Bearer stale_old_token_from_localstorage"},
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertTrue(r_ok.get_json()["is_companion"])
            self.assertGreaterEqual(len(fresh_db.list_paired_devices()), 1)

    def test_4_explicit_mobile_logout_and_laptop_revoke(self) -> None:
        with (
            patch.object(srv_mod, "db", self.test_db),
            patch("safety.companion_auth.companion_auth", self.auth_mgr),
        ):
            self.test_db.update_prefs({"remote_access_enabled": True})
            ch1 = self.auth_mgr.create_pairing_challenge("http://192.168.1.10:5050")
            self.client.get(
                f"/pair?code={ch1['code']}",
                environ_base={"REMOTE_ADDR": "192.168.1.77"},
                headers={"User-Agent": "iPhone"},
            )
            cookie_val = self.client.get_cookie(SESSION_COOKIE_NAME).value

            # Explicit mobile Log Out invalidates ONLY that phone session & clears cookie
            r_out = self.client.post("/api/companion/logout", environ_base={"REMOTE_ADDR": "192.168.1.77"})
            self.assertEqual(r_out.status_code, 200)
            self.assertTrue(r_out.get_json()["success"])
            self.assertIn("Max-Age=0", "\n".join(r_out.headers.getlist("Set-Cookie")))

            # Even replaying old cookie bytes fails with 401 immediately
            self.client.set_cookie(SESSION_COOKIE_NAME, cookie_val)
            r_blocked = self.client.get("/api/conversations", environ_base={"REMOTE_ADDR": "192.168.1.77"})
            self.assertEqual(r_blocked.status_code, 401)

            # Pair a second phone, then test laptop Revoke All Devices
            ch2 = self.auth_mgr.create_pairing_challenge("http://192.168.1.10:5050")
            r_ex2 = self.client.post(
                "/api/companion/pair/exchange",
                json={"code": ch2["code"], "device_name": "Work Phone"},
                environ_base={"REMOTE_ADDR": "192.168.1.80"},
            )
            self.assertEqual(r_ex2.status_code, 200)
            tok2 = r_ex2.get_json()["token"]
            r_rev_all = self.client.post("/api/companion/devices/revoke_all", environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_rev_all.status_code, 200)
            self.assertGreaterEqual(r_rev_all.get_json()["revoked_count"], 1)
            r_after = self.client.get(
                "/api/conversations",
                environ_base={"REMOTE_ADDR": "192.168.1.80"},
                headers={"Authorization": f"Bearer {tok2}"},
            )
            self.assertEqual(r_after.status_code, 401)

    def test_5_zero_exposure_security_boundaries_and_secret_redaction(self) -> None:
        with (
            patch.object(srv_mod, "db", self.test_db),
            patch("safety.companion_auth.companion_auth", self.auth_mgr),
        ):
            self.test_db.update_prefs({"remote_access_enabled": True})
            for method, url in (
                ("POST", "/api/chat"),
                ("GET", "/api/conversations"),
                ("POST", "/api/attachments"),
                ("GET", "/api/artifacts/download/nonexistent"),
                ("GET", "/api/companion/screen_peek"),
                ("GET", "/api/companion/pending"),
                ("POST", "/api/permission_response"),
            ):
                fn = self.client.get if method == "GET" else self.client.post
                r = fn(url, environ_base={"REMOTE_ADDR": "192.168.1.88"})
                self.assertEqual(r.status_code, 401, f"Expected 401 on unauthenticated {method} {url}")

            # Laptop-only endpoints return 403 even if forged proxy header on 127.0.0.1
            r_pair = self.client.post(
                "/api/companion/pair/create",
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
                headers={"X-Forwarded-For": "100.64.0.99"},
            )
            self.assertEqual(r_pair.status_code, 403)
            r_devs = self.client.get(
                "/api/companion/devices",
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
                headers={"Tailscale-User-Login": "attacker@example"},
            )
            self.assertEqual(r_devs.status_code, 403)

            # Paired tokens must remain scrubbed by runtime secret redaction
            ch = self.auth_mgr.create_pairing_challenge("https://laptop.tailnet.ts.net")
            _, ex, _ = self.auth_mgr.exchange_pairing_code(
                ch["code"], client_ip="100.64.0.10", user_agent="Pixel", device_name="Pixel", db_obj=self.test_db
            )
            self.assertNotIn(ex["token"], redact_secrets(f"Authorization: Bearer {ex['token']}"))


if __name__ == "__main__":
    unittest.main()

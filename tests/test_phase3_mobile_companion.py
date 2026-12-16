"""Phase 3 Verification: Zero-Exposure Mobile Companion, Pairing, Screen Peek, File Drop & PWA Assets."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config as cfg_mod
import server as srv_mod
from memory.database import AriaDatabase
from safety.companion_auth import CompanionAuthManager


def _jpeg_bytes(w: int = 320, h: int = 180) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 42, 34)).save(buf, format="JPEG")
    return buf.getvalue()


class TestPhase3MobileCompanion(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.test_db = AriaDatabase(Path(self.td.name) / "phase3.db")
        self.auth_mgr = CompanionAuthManager()
        self.client = srv_mod.app.test_client()

    def tearDown(self) -> None:
        self.td.cleanup()

    def test_a_zero_exposure_auth_qr_pairing_and_revocation(self) -> None:
        with (
            patch.object(srv_mod, "db", self.test_db),
            patch("safety.companion_auth.companion_auth", self.auth_mgr),
        ):
            # 1. Remote disabled -> 403
            self.test_db.update_prefs({"remote_access_enabled": False})
            r_off = self.client.get("/api/status", environ_base={"REMOTE_ADDR": "192.168.1.50"})
            self.assertEqual(r_off.status_code, 403)

            # 2. Proxy/Tailscale forwarded header on 127.0.0.1 is NOT treated as direct loopback!
            r_proxy = self.client.get(
                "/api/status",
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
                headers={"X-Forwarded-For": "100.64.0.9"},
            )
            self.assertEqual(r_proxy.status_code, 403)

            # 3. Remote enabled without valid token -> 401
            self.test_db.update_prefs({"remote_access_enabled": True})
            r_unauth = self.client.get("/api/conversations", environ_base={"REMOTE_ADDR": "192.168.1.50"})
            self.assertEqual(r_unauth.status_code, 401)

            # 4. Pair creation rejected from remote, allowed from direct loopback
            r_rem_pair = self.client.post(
                "/api/companion/pair/create",
                json={},
                environ_base={"REMOTE_ADDR": "192.168.1.50"},
            )
            self.assertEqual(r_rem_pair.status_code, 403)

            r_pair = self.client.post(
                "/api/companion/pair/create",
                json={"device_label": "Pixel Test"},
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(r_pair.status_code, 200)
            pdata = r_pair.get_json()
            self.assertTrue(pdata.get("code"))
            self.assertIn("<svg", pdata.get("qr_svg", ""))

            # 5. Exchange code once -> succeeds with paired token; second reuse -> rejected 401
            r_ex = self.client.post(
                "/api/companion/pair/exchange",
                json={"code": pdata["code"], "device_name": "Pixel 9"},
                environ_base={"REMOTE_ADDR": "100.64.0.12"},
            )
            self.assertEqual(r_ex.status_code, 200)
            tok = r_ex.get_json()["token"]
            dev_id = r_ex.get_json()["device_id"]

            r_reuse = self.client.post(
                "/api/companion/pair/exchange",
                json={"code": pdata["code"], "device_name": "Attacker"},
                environ_base={"REMOTE_ADDR": "100.64.0.99"},
            )
            self.assertEqual(r_reuse.status_code, 401)

            # 6. Paired token authorizes proxied Tailscale/LAN calls cleanly
            r_ok = self.client.get(
                "/api/conversations",
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
                headers={"Tailscale-User-Login": "user@example", "Authorization": f"Bearer {tok}"},
            )
            self.assertEqual(r_ok.status_code, 200)

            # 7. Instant revocation blocks previously valid token immediately (401)
            r_rev = self.client.post(
                f"/api/companion/devices/{dev_id}/revoke",
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(r_rev.status_code, 200)
            r_after = self.client.get(
                "/api/conversations",
                environ_base={"REMOTE_ADDR": "192.168.1.50"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            self.assertEqual(r_after.status_code, 401)

    def test_b_remote_approval_emergency_stop_and_screen_peek_gating(self) -> None:
        with (
            patch.object(srv_mod, "db", self.test_db),
            patch("safety.companion_auth.companion_auth", self.auth_mgr),
        ):
            self.test_db.update_prefs({"remote_access_enabled": True, "remote_screen_peek_enabled": False})
            ch = self.auth_mgr.create_pairing_challenge("https://laptop.tail.ts.net")
            _, ex, _ = self.auth_mgr.exchange_pairing_code(
                ch["code"], client_ip="100.64.0.2", user_agent="iOS", device_name="iPhone", db_obj=self.test_db
            )
            hdrs = {"Authorization": f"Bearer {ex['token']}"}

            # Screen peek MUST fail cleanly when opt-in toggle is disabled
            r_peek_off = self.client.get("/api/companion/screen_peek", environ_base={"REMOTE_ADDR": "100.64.0.2"}, headers=hdrs)
            self.assertEqual(r_peek_off.status_code, 403)

            # Enable opt-in screen peek -> fresh JPEG served on demand with no-store
            self.test_db.update_prefs({"remote_screen_peek_enabled": True})
            with patch("safety.companion_auth.capture_remote_screen_peek_jpeg", return_value=_jpeg_bytes()):
                r_peek_on = self.client.get("/api/companion/screen_peek", environ_base={"REMOTE_ADDR": "100.64.0.2"}, headers=hdrs)
            self.assertEqual(r_peek_on.status_code, 200)
            self.assertEqual(r_peek_on.mimetype, "image/jpeg")
            self.assertGreater(len(r_peek_on.data), 100)

            # Remote approval end-to-end
            perm_result: dict[str, bool] = {}

            def _waiter() -> None:
                perm_result["approved"] = srv_mod.backend._ask_permission_web("Send Email", "Send quarterly summary?", "high")

            t = threading.Thread(target=_waiter, daemon=True)
            t.start()
            pending_id = ""
            for _ in range(40):
                pend = self.client.get("/api/companion/pending", environ_base={"REMOTE_ADDR": "100.64.0.2"}, headers=hdrs).get_json()
                if pend.get("pending_permissions"):
                    pending_id = pend["pending_permissions"][0]["id"]
                    break
                time.sleep(0.05)
            self.assertTrue(pending_id, "Expected pending approval exposed on /api/companion/pending")

            r_app = self.client.post(
                "/api/permission_response",
                json={"id": pending_id, "approved": True},
                environ_base={"REMOTE_ADDR": "100.64.0.2"},
                headers=hdrs,
            )
            self.assertEqual(r_app.status_code, 200)
            t.join(timeout=2.0)
            self.assertTrue(perm_result.get("approved"))

            # Remote Emergency Stop works cleanly when authenticated
            r_stop = self.client.post("/api/cancel", environ_base={"REMOTE_ADDR": "100.64.0.2"}, headers=hdrs)
            self.assertEqual(r_stop.status_code, 200)
            self.assertTrue(r_stop.get_json().get("success"))

    def test_c_mobile_upload_and_artifact_download_path_traversal_safety(self) -> None:
        doc_path = cfg_mod.DOCUMENTS_DIR / f"mobile_dl_{uuid.uuid4().hex[:8]}.txt"
        uploaded_files: list[Path] = []
        try:
            doc_path.write_text("Verified mobile companion report payload.", encoding="utf-8")
            with (
                patch.object(srv_mod, "db", self.test_db),
                patch("safety.companion_auth.companion_auth", self.auth_mgr),
            ):
                self.test_db.update_prefs({"remote_access_enabled": True})
                ch = self.auth_mgr.create_pairing_challenge("http://127.0.0.1:5050")
                _, ex, _ = self.auth_mgr.exchange_pairing_code(
                    ch["code"], client_ip="192.168.1.7", user_agent="Android", device_name="Phone", db_obj=self.test_db
                )
                hdrs = {"Authorization": f"Bearer {ex['token']}"}

                # Phone camera/file upload sanitizes traversal filename safely inside TEMP_DIR/uploads
                r_up = self.client.post(
                    "/api/attachments",
                    data={"files": (io.BytesIO(_jpeg_bytes()), "../../../../evil_whiteboard.jpg")},
                    content_type="multipart/form-data",
                    environ_base={"REMOTE_ADDR": "192.168.1.7"},
                    headers=hdrs,
                )
                self.assertEqual(r_up.status_code, 200)
                up_files = r_up.get_json().get("files") or []
                self.assertEqual(len(up_files), 1)
                saved_up = Path(up_files[0]["path"])
                uploaded_files.append(saved_up)
                self.assertTrue(saved_up.is_file())
                self.assertEqual(saved_up.parent.resolve(), (cfg_mod.TEMP_DIR / "uploads").resolve())

                # Safe artifact download
                art_rec = self.test_db.register_artifact(
                    file_path=str(doc_path),
                    artifact_type="txt",
                    task_id="t-mob",
                    verified=True,
                )
                r_dl = self.client.get(f"/api/artifacts/download/{art_rec['id']}", environ_base={"REMOTE_ADDR": "192.168.1.7"}, headers=hdrs)
                self.assertEqual(r_dl.status_code, 200)
                self.assertIn(b"Verified mobile companion report payload", r_dl.data)
                r_dl.close()

                # Path-traversal / outside-sandbox artifact blocked cleanly (403)
                bad_id = f"bad-{uuid.uuid4().hex[:8]}"
                with self.test_db._connect() as conn:
                    conn.execute(
                        "INSERT INTO artifacts(id, task_id, conversation_id, name, file_path, artifact_type, size_bytes, verified, verification_summary, created_at) "
                        "VALUES (?, ?, '', ?, ?, 'ini', 10, 0, '', 0.0)",
                        (bad_id, "t-bad", "win.ini", r"C:\Windows\..\Windows\win.ini"),
                    )
                r_bad = self.client.get(f"/api/artifacts/download/{bad_id}", environ_base={"REMOTE_ADDR": "192.168.1.7"}, headers=hdrs)
                self.assertEqual(r_bad.status_code, 403)
        finally:
            doc_path.unlink(missing_ok=True)
            for p in uploaded_files:
                p.unlink(missing_ok=True)

    def test_d_pwa_manifest_icons_sw_and_mobile_ui_assets(self) -> None:
        for url, check in (
            ("/manifest.webmanifest", lambda r: self.assertEqual(json.loads(r.data.decode("utf-8")).get("display"), "standalone")),
            ("/sw.js", lambda r: self.assertIn(b"/api/", r.data)),
            ("/icons/icon-192.png", lambda r: self.assertGreater(len(r.data), 200)),
            ("/icons/icon-512.png", lambda r: self.assertGreater(len(r.data), 200)),
            ("/style.css", lambda r: self.assertIn(b"@media (max-width: 768px)", r.data)),
            ("/", lambda r: (self.assertIn(b"mobile-sticky-stop", r.data), self.assertIn(b"file-camera-input", r.data))),
        ):
            r = self.client.get(url)
            try:
                self.assertEqual(r.status_code, 200, url)
                check(r)
            finally:
                r.close()


if __name__ == "__main__":
    unittest.main()

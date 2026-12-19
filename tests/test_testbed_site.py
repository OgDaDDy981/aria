"""Regression and API contract tests for the NovaCloud benchmark testbed site."""

from __future__ import annotations

import pytest

from tests.testbed_site.app import MEDIA_DIR, app
from tests.testbed_site.media_gen import ensure_testbed_media


@pytest.fixture(autouse=True)
def _clean_testbed_state():
    ensure_testbed_media(MEDIA_DIR)
    client = app.test_client()
    res = client.post("/api/reset")
    assert res.status_code == 200
    yield


def test_spa_routes_and_static_assets_serve_cleanly():
    client = app.test_client()
    for route in ("/", "/orders", "/support", "/media", "/team"):
        res = client.get(route)
        assert res.status_code == 200, route
        html = res.get_data(as_text=True)
        assert "NovaCloud Suite" in html
        assert "/static/styles.css" in html
        assert "/static/app.js" in html

    for asset in ("/static/styles.css", "/static/app.js", "/static/media/workspace-tour.mp4", "/static/media/analytics-deepdive.mp4"):
        res = client.get(asset)
        assert res.status_code == 200, asset
        assert len(res.data) > 500


def test_catalog_filters_out_of_stock_and_checkout_workflow():
    client = app.test_client()

    # Audio category includes out-of-stock headphones ($279) and in-stock mic ($119)
    res_audio = client.get("/api/catalog?category=Audio&delay_ms=0")
    assert res_audio.status_code == 200
    items = res_audio.get_json()["items"]
    assert len(items) == 2

    res_avail = client.get("/api/catalog?category=Audio&max_price=150&in_stock=1&delay_ms=0")
    avail = res_avail.get_json()["items"]
    assert [it["id"] for it in avail] == ["prd-mic-usb"]

    # Out-of-stock product must be rejected cleanly
    bad_oos = client.post("/api/cart/add", json={"product_id": "prd-anc-studio", "variant": "Graphite Matte", "qty": 1})
    assert bad_oos.status_code == 400

    # Variant validation must reject missing variant
    bad_var = client.post("/api/cart/add", json={"product_id": "prd-nvme-2tb", "variant": "", "qty": 1})
    assert bad_var.status_code == 400

    # Add PulseDrive NVMe ($189) + apply NOVA15 (-15% = -28.35 -> 160.65) + express (+18.00 -> 178.65)
    ok_add = client.post("/api/cart/add", json={"product_id": "prd-nvme-2tb", "variant": "2TB Midnight", "qty": 1})
    assert ok_add.status_code == 200
    assert client.post("/api/cart/promo", json={"code": "EXPIRED20"}).status_code == 400
    ok_promo = client.post("/api/cart/promo", json={"code": "NOVA15"})
    assert ok_promo.status_code == 200
    assert ok_promo.get_json()["cart"]["total"] == 160.65

    chk = client.post(
        "/api/checkout?delay_ms=0",
        json={
            "customer_name": "Ananya Rao",
            "email": "ananya@novacloud.local",
            "shipping_address": "88 MG Road Bengaluru",
            "shipping_method": "express",
        },
    )
    assert chk.status_code == 200
    order = chk.get_json()["order"]
    assert order["total"] == 178.65
    assert order["promo_code"] == "NOVA15"
    assert order["shipping_method"] == "express"


def test_support_media_team_and_notifications_stateful_flows():
    client = app.test_client()

    # Tickets: filter -> create -> reply -> resolve
    high = client.get("/api/tickets?priority=High").get_json()["tickets"]
    assert len(high) == 1 and high[0]["id"] == "TKT-101"

    new_tkt = client.post(
        "/api/tickets",
        json={
            "subject": "NVMe throughput drops on USB4 port",
            "category": "Software",
            "priority": "High",
            "order_id": "ORD-4895",
            "description": "Sustained write drops below 900 MB/s after 2 minutes of copying.",
        },
    )
    assert new_tkt.status_code == 200
    tid = new_tkt.get_json()["ticket"]["id"]
    assert client.post(f"/api/tickets/{tid}/reply", json={"text": "Reproduced on Windows 11 host."}).status_code == 200
    resolved = client.post(f"/api/tickets/{tid}/resolve").get_json()["ticket"]
    assert resolved["status"] == "Resolved"

    # Media: search & upvote
    media = client.get("/api/media?q=RBAC").get_json()["media"]
    assert len(media) == 1 and media[0]["id"] == "vid-analytics-deepdive"
    liked = client.post("/api/media/vid-analytics-deepdive/like").get_json()["media"]
    assert liked["likes"] == 62

    # Team RBAC: role update + activate + invite
    patched = client.patch("/api/team/usr-3", json={"role": "Editor"}).get_json()["member"]
    assert patched["role"] == "Editor"
    activated = client.patch("/api/team/usr-4", json={"active": True}).get_json()["member"]
    assert activated["active"] is True
    invited = client.post(
        "/api/team",
        json={"name": "Devika Sen", "email": "devika@novacloud.local", "department": "Security", "role": "Admin"},
    )
    assert invited.status_code == 200

    # Notifications & reset
    assert client.get("/api/notifications").get_json()["unread_count"] == 3
    assert client.post("/api/notifications/read_all").get_json()["unread_count"] == 0
    assert client.post("/api/reset").status_code == 200
    assert client.get("/api/notifications").get_json()["unread_count"] == 3
    assert len(client.get("/api/tickets").get_json()["tickets"]) == 3

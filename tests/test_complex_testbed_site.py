"""API & stateful workflow regression tests for the AetherGrid Console complex testbed site."""

from __future__ import annotations

import pytest

from tests.complex_testbed_site.app import MEDIA_DIR, app
from tests.complex_testbed_site.media_gen import ensure_complex_media


@pytest.fixture(autouse=True)
def _clean_state():
    ensure_complex_media(MEDIA_DIR)
    c = app.test_client()
    assert c.post("/api/reset").status_code == 200
    yield


def test_routes_assets_and_overview_telemetry():
    c = app.test_client()
    for route in ("/", "/clusters", "/deployments", "/finops", "/incidents", "/access"):
        res = c.get(route)
        assert res.status_code == 200, route
        html = res.get_data(as_text=True)
        assert "AetherGrid" in html
        assert "/static/charts.js" in html
        assert "/static/app.js" in html

    for asset in (
        "/static/styles.css",
        "/static/charts.js",
        "/static/app.js",
        "/static/media/sev1-failover-drill.mp4",
        "/static/media/gpu-coldstart-postmortem.mp4",
    ):
        res = c.get(asset)
        assert res.status_code == 200, asset
        assert len(res.data) > 500

    ov = c.get("/api/overview?timeframe=7D&region=us-east-1&delay_ms=0")
    assert ov.status_code == 200
    body = ov.get_json()
    assert body["kpis"]["cluster_count"] == 2
    assert len(body["series"]["labels"]) == 6


def test_clusters_wizard_scaling_and_bulk_operations():
    c = app.test_client()
    # Guardrails required
    bad = c.post("/api/clusters", json={"name": "vortex-prod-01", "region": "eu-central-1", "tier": "Compute C7g", "min_nodes": 4, "max_nodes": 12, "guardrails": False})
    assert bad.status_code == 400

    created = c.post("/api/clusters", json={"name": "vortex-prod-01", "region": "eu-central-1", "tier": "Compute C7g", "env": "Production", "min_nodes": 4, "max_nodes": 16, "multi_az": True, "guardrails": True})
    assert created.status_code == 200
    cid = created.get_json()["cluster"]["id"]

    # Out-of-bounds scale rejected cleanly
    assert c.patch(f"/api/clusters/{cid}", json={"nodes": 99}).status_code == 400
    scaled = c.patch(f"/api/clusters/{cid}", json={"nodes": 10})
    assert scaled.status_code == 200
    assert scaled.get_json()["cluster"]["nodes"] == 10

    # Bulk cordon
    bulk = c.post("/api/clusters/bulk_cordon", json={"ids": [cid]})
    assert bulk.status_code == 200 and bulk.get_json()["updated"] == 1


def test_deployments_finops_incidents_media_and_access_audit():
    c = app.test_client()

    # Safety gate enforcement on dep-402
    assert c.post("/api/deployments/dep-402/promote", json={"checks_verified": True, "confirm_phrase": "YES"}).status_code == 400
    assert c.post("/api/deployments/dep-402/promote", json={"checks_verified": False, "confirm_phrase": "PROMOTE"}).status_code == 400
    prom = c.post("/api/deployments/dep-402/promote", json={"checks_verified": True, "confirm_phrase": "PROMOTE"})
    assert prom.status_code == 200 and prom.get_json()["deployment"]["status"] == "Succeeded"

    # FinOps credit + right-sizing + dispute
    assert c.post("/api/finops/credit", json={"code": "LEGACY10"}).status_code == 400
    assert c.post("/api/finops/credit", json={"code": "CLOUD20"}).status_code == 200
    assert c.post("/api/finops/recommendations/rec-01/apply").status_code == 200
    fin = c.get("/api/finops?page=1&delay_ms=0").get_json()
    assert fin["promo_code"] == "CLOUD20"
    assert fin["net_spend"] < fin["raw_spend"]
    assert c.post("/api/finops/invoices/INV-2026-12/dispute", json={"reason": "Egress surcharge mismatch"}).status_code == 200

    # Incidents + briefing bookmark
    inc = c.post("/api/incidents", json={"title": "Redis saturation in us-east-1", "severity": "SEV-1", "cluster": "tensor-gpu-inference-02", "summary": "Cache miss storm raising P99 latency"})
    assert inc.status_code == 200
    iid = inc.get_json()["incident"]["id"]
    assert c.patch(f"/api/incidents/{iid}", json={"status": "Mitigated", "note": "Scaled shards cleanly"}).status_code == 200
    assert c.post("/api/briefings/brf-gpu/bookmark").get_json()["briefing"]["bookmarked"] is True

    # Team RBAC + Scoped API token + Audit log verification + notifications + reset
    assert c.patch("/api/team/mem-3", json={"role": "SRE Admin"}).get_json()["member"]["role"] == "SRE Admin"
    assert c.patch("/api/team/mem-4", json={"active": True}).get_json()["member"]["active"] is True
    tok = c.post("/api/tokens", json={"name": "terraform-sync", "expiry": "90d", "scopes": ["read:clusters", "write:deploys"]})
    assert tok.status_code == 200 and tok.get_json()["secret_once"].startswith("ag_live_")

    audit = c.get("/api/audit?q=deploy.promote").get_json()["audit_log"]
    assert len(audit) >= 1

    assert c.post("/api/notifications/read_all").get_json()["unread_count"] == 0
    assert c.post("/api/reset").status_code == 200
    assert c.get("/api/notifications").get_json()["unread_count"] == 3

"""
AetherGrid Console — Complex Real-World Cloud, FinOps & Release Command Backend.
Serves multi-route enterprise SaaS views and full REST state APIs with validation,
audit logging, simulated latency, H.264/AAC briefings, and `/api/reset`.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from pathlib import Path
import secrets
import threading
import time
import uuid

from flask import Flask, jsonify, render_template, request

from tests.complex_testbed_site.seed_data import (
    SEED_AUDIT,
    SEED_BRIEFINGS,
    SEED_CLUSTERS,
    SEED_DEPLOYMENTS,
    SEED_FINOPS_BUDGETS,
    SEED_INCIDENTS,
    SEED_INVOICES,
    SEED_NOTIFICATIONS,
    SEED_RECOMMENDATIONS,
    SEED_TEAM,
    SEED_TOKENS,
    TELEMETRY_SERIES,
)

BASE_DIR = Path(__file__).resolve().parent
MEDIA_DIR = BASE_DIR / "static" / "media"

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
)

_LOCK = threading.RLock()
_STATE: dict = {}


def _log_audit(actor: str, action: str, target: str, detail: str) -> None:
    _STATE["audit_log"].insert(0, {
        "id": f"aud-{uuid.uuid4().hex[:6]}",
        "time": time.strftime("%H:%M:%S"),
        "actor": actor,
        "action": action,
        "target": target,
        "detail": detail,
    })


def reset_state() -> None:
    with _LOCK:
        _STATE.clear()
        _STATE.update({
            "clusters": deepcopy(SEED_CLUSTERS),
            "deployments": deepcopy(SEED_DEPLOYMENTS),
            "budgets": deepcopy(SEED_FINOPS_BUDGETS),
            "recommendations": deepcopy(SEED_RECOMMENDATIONS),
            "invoices": deepcopy(SEED_INVOICES),
            "promo_code": "",
            "incidents": deepcopy(SEED_INCIDENTS),
            "briefings": deepcopy(SEED_BRIEFINGS),
            "team": deepcopy(SEED_TEAM),
            "tokens": deepcopy(SEED_TOKENS),
            "notifications": deepcopy(SEED_NOTIFICATIONS),
            "audit_log": deepcopy(SEED_AUDIT),
        })


reset_state()


def _maybe_delay() -> None:
    raw = request.args.get("delay_ms")
    ms = int(raw) if (raw and raw.isdigit()) else 75
    if ms > 0:
        time.sleep(min(ms, 1500) / 1000.0)


@app.route("/")
@app.route("/clusters")
@app.route("/deployments")
@app.route("/finops")
@app.route("/incidents")
@app.route("/access")
def spa_shell():
    return render_template("index.html")


@app.route("/api/health", methods=["GET"])
def api_health():
    with _LOCK:
        return jsonify({"ok": True, "service": "AetherGrid Console", "clusters": len(_STATE["clusters"]), "incidents": len(_STATE["incidents"])})


@app.route("/api/reset", methods=["POST"])
def api_reset():
    reset_state()
    return jsonify({"success": True, "message": "AetherGrid workspace reset to clean seed state."})


@app.route("/api/overview", methods=["GET"])
def api_overview():
    _maybe_delay()
    tf = str(request.args.get("timeframe") or "24H").upper()
    region = str(request.args.get("region") or "All").strip()
    series = deepcopy(TELEMETRY_SERIES.get(tf, TELEMETRY_SERIES["24H"]))
    scale = 1.0 if region == "All" else (0.52 if region == "us-east-1" else 0.31)
    series["rps"] = [round(v * scale, 1) for v in series["rps"]]

    with _LOCK:
        cls_list = [c for c in _STATE["clusters"] if region == "All" or c["region"] == region]
        total_nodes = sum(c["nodes"] for c in cls_list)
        avg_cpu = round(sum(c["cpu_pct"] for c in cls_list) / max(1, len(cls_list)), 1)
        avg_p99 = round(sum(c["p99_ms"] for c in cls_list) / max(1, len(cls_list)), 1)
        open_inc = sum(1 for i in _STATE["incidents"] if i["status"] != "Resolved")
        total_burn = round(sum(b["spend"] for b in _STATE["budgets"]), 2)
        audit_head = deepcopy(_STATE["audit_log"][:6])
        return jsonify({
            "kpis": {
                "cluster_count": len(cls_list),
                "total_nodes": total_nodes,
                "avg_cpu_pct": avg_cpu,
                "avg_p99_ms": avg_p99,
                "monthly_burn": total_burn,
                "open_incidents": open_inc,
                "sla_pct": 99.97 if open_inc == 0 else 99.91,
            },
            "timeframe": tf,
            "region": region,
            "series": series,
            "recent_audit": audit_head,
        })


@app.route("/api/clusters", methods=["GET", "POST"])
def api_clusters():
    if request.method == "GET":
        _maybe_delay()
        q = str(request.args.get("q") or "").strip().lower()
        env = str(request.args.get("env") or "All").strip()
        health = str(request.args.get("health") or "All").strip()
        sort_col = str(request.args.get("sort") or "name").strip()
        sort_dir = str(request.args.get("dir") or "asc").strip().lower()
        with _LOCK:
            rows = deepcopy(_STATE["clusters"])
        out = []
        for c in rows:
            if q and q not in c["name"].lower() and q not in c["region"].lower() and q not in c["tier"].lower():
                continue
            if env != "All" and c["env"].lower() != env.lower():
                continue
            if health != "All" and c["health"].lower() != health.lower():
                continue
            out.append(c)
        key_fn = {
            "cpu_pct": lambda x: x["cpu_pct"],
            "nodes": lambda x: x["nodes"],
            "monthly_cost": lambda x: x["monthly_cost"],
        }.get(sort_col, lambda x: x["name"].lower())
        out.sort(key=key_fn, reverse=(sort_dir == "desc"))
        return jsonify({"clusters": out})

    data = request.json or {}
    name = str(data.get("name") or "").strip()
    region = str(data.get("region") or "us-east-1").strip()
    tier = str(data.get("tier") or "Compute C7g").strip()
    env = str(data.get("env") or "Production").strip()
    min_nodes = int(data.get("min_nodes") or 2)
    max_nodes = int(data.get("max_nodes") or 12)
    multi_az = bool(data.get("multi_az", True))
    guardrails = bool(data.get("guardrails", False))

    if len(name) < 4:
        return jsonify({"success": False, "error": "Cluster name must be at least 4 characters."}), 400
    if min_nodes < 1 or max_nodes < min_nodes:
        return jsonify({"success": False, "error": "Max nodes must be >= min nodes (>= 1)."}), 400
    if not guardrails:
        return jsonify({"success": False, "error": "You must enable Guardrails before provisioning a cluster."}), 400

    unit_cost = 1450.0 if "GPU" in tier else (340.0 if "Memory" in tier else 220.0)
    monthly = round(min_nodes * unit_cost * (1.15 if multi_az else 1.0), 2)
    with _LOCK:
        if any(c["name"].lower() == name.lower() for c in _STATE["clusters"]):
            return jsonify({"success": False, "error": f"Cluster '{name}' already exists."}), 400
        rec = {
            "id": f"cls-{uuid.uuid4().hex[:5]}",
            "name": name,
            "region": region,
            "env": env,
            "tier": tier,
            "health": "Healthy",
            "nodes": min_nodes,
            "min_nodes": min_nodes,
            "max_nodes": max_nodes,
            "cpu_pct": 18,
            "mem_pct": 24,
            "p99_ms": 22,
            "monthly_cost": monthly,
            "spot_pct": 20 if env != "Production" else 0,
            "multi_az": multi_az,
            "guardrails": True,
            "maintenance": False,
            "kernel": "6.8.12-aether-rt",
            "pods": min_nodes * 16,
            "sparkline": [14, 15, 16, 17, 18, 17, 18, 18],
        }
        _STATE["clusters"].insert(0, rec)
        _log_audit("operator@aethergrid.io", "cluster.provision", name, f"Provisioned {tier} in {region} ({min_nodes}-{max_nodes} nodes)")
        return jsonify({"success": True, "cluster": deepcopy(rec)})


@app.route("/api/clusters/<cid>", methods=["PATCH"])
def api_cluster_patch(cid: str):
    data = request.json or {}
    with _LOCK:
        c = next((x for x in _STATE["clusters"] if x["id"] == cid), None)
        if not c:
            return jsonify({"success": False, "error": "Cluster not found."}), 404
        if "nodes" in data:
            n = int(data["nodes"])
            if n < c["min_nodes"] or n > c["max_nodes"]:
                return jsonify({"success": False, "error": f"Target nodes must stay between {c['min_nodes']} and {c['max_nodes']}."}), 400
            old_n = max(1, c["nodes"])
            c["monthly_cost"] = round(c["monthly_cost"] * (n / float(old_n)), 2)
            c["nodes"] = n
            c["pods"] = n * 22
            if n > old_n and c["health"] == "Degraded":
                c["cpu_pct"] = max(45, c["cpu_pct"] - 18)
                c["p99_ms"] = max(48, c["p99_ms"] - 62)
                c["health"] = "Healthy"
        if "maintenance" in data:
            c["maintenance"] = bool(data["maintenance"])
            c["health"] = "Maintenance" if c["maintenance"] else "Healthy"
        _log_audit("operator@aethergrid.io", "cluster.scale", c["name"], f"nodes={c['nodes']}, maintenance={c['maintenance']}")
        return jsonify({"success": True, "cluster": deepcopy(c)})


@app.route("/api/clusters/bulk_cordon", methods=["POST"])
def api_clusters_bulk():
    ids = list((request.json or {}).get("ids") or [])
    if not ids:
        return jsonify({"success": False, "error": "Select at least one cluster row."}), 400
    with _LOCK:
        count = 0
        for c in _STATE["clusters"]:
            if c["id"] in ids:
                c["maintenance"] = True
                c["health"] = "Maintenance"
                count += 1
        _log_audit("operator@aethergrid.io", "cluster.bulk_cordon", f"{count} cluster(s)", ",".join(ids))
        return jsonify({"success": True, "updated": count})


@app.route("/api/deployments", methods=["GET", "POST"])
def api_deployments():
    if request.method == "GET":
        _maybe_delay()
        status_f = str(request.args.get("status") or "All").strip()
        service_f = str(request.args.get("service") or "All").strip()
        with _LOCK:
            rows = deepcopy(_STATE["deployments"])
        out = [
            d for d in rows
            if (status_f == "All" or d["status"].lower() == status_f.lower())
            and (service_f == "All" or d["service"].lower() == service_f.lower())
        ]
        return jsonify({"deployments": out})

    data = request.json or {}
    svc = str(data.get("service") or "").strip()
    version = str(data.get("version") or "").strip()
    env = str(data.get("env") or "Production").strip()
    strategy = str(data.get("strategy") or "Canary 10%").strip()
    region = str(data.get("region") or "us-east-1").strip()
    if not svc or len(version) < 2:
        return jsonify({"success": False, "error": "Service and semantic version tag are required."}), 400
    with _LOCK:
        rec = {
            "id": f"dep-{400 + len(_STATE['deployments']) + 1}",
            "service": svc,
            "version": version,
            "env": env,
            "region": region,
            "strategy": strategy,
            "status": "Awaiting Approval" if "Canary" in strategy else "Running",
            "commit": uuid.uuid4().hex[:7],
            "author": "operator@aethergrid.io",
            "canary_err_pct": 0.01,
            "latency_delta_ms": -4,
            "created_at": "Just now",
            "diff_summary": f"+ Triggered {strategy} rollout for {svc} {version} on {region}.",
            "notes": "Live pipeline initialized via Console.",
        }
        _STATE["deployments"].insert(0, rec)
        _log_audit("operator@aethergrid.io", "deploy.trigger", f"{svc} {version}", f"strategy={strategy}, env={env}")
        return jsonify({"success": True, "deployment": deepcopy(rec)})


@app.route("/api/deployments/<did>/promote", methods=["POST"])
def api_deploy_promote(did: str):
    data = request.json or {}
    checks_ok = bool(data.get("checks_verified"))
    phrase = str(data.get("confirm_phrase") or "").strip().upper()
    if not checks_ok:
        return jsonify({"success": False, "error": "Verify canary metrics checkbox before promoting."}), 400
    if phrase != "PROMOTE":
        return jsonify({"success": False, "error": "Type PROMOTE exactly to pass the release gate."}), 400
    with _LOCK:
        d = next((x for x in _STATE["deployments"] if x["id"] == did), None)
        if not d:
            return jsonify({"success": False, "error": "Deployment not found."}), 404
        d["status"] = "Succeeded"
        d["notes"] = "Promoted 100% after passing human safety gate."
        _log_audit("operator@aethergrid.io", "deploy.promote", f"{d['id']} ({d['service']})", f"Promoted {d['version']} to 100%")
        return jsonify({"success": True, "deployment": deepcopy(d)})


@app.route("/api/deployments/<did>/rollback", methods=["POST"])
def api_deploy_rollback(did: str):
    with _LOCK:
        d = next((x for x in _STATE["deployments"] if x["id"] == did), None)
        if not d:
            return jsonify({"success": False, "error": "Deployment not found."}), 404
        d["status"] = "Rolled Back"
        d["notes"] = "Manual rollback executed via AetherGrid Release Gate."
        _log_audit("operator@aethergrid.io", "deploy.rollback", f"{d['id']} ({d['service']})", f"Rolled back {d['version']}")
        return jsonify({"success": True, "deployment": deepcopy(d)})


@app.route("/api/finops", methods=["GET"])
def api_finops():
    _maybe_delay()
    page = max(1, int(request.args.get("page") or 1))
    per_page = 3
    with _LOCK:
        budgets = deepcopy(_STATE["budgets"])
        recs = deepcopy(_STATE["recommendations"])
        invs = deepcopy(_STATE["invoices"])
        promo = _STATE["promo_code"]
        raw_total = round(sum(b["spend"] for b in budgets), 2)
        credit_pct = 0.20 if promo == "CLOUD20" else 0.0
        net_spend = round(raw_total * (1.0 - credit_pct), 2)
        total_pages = max(1, (len(invs) + per_page - 1) // per_page)
        page = min(page, total_pages)
        start = (page - 1) * per_page
        return jsonify({
            "budgets": budgets,
            "recommendations": recs,
            "invoices": invs[start:start + per_page],
            "invoice_page": page,
            "invoice_total_pages": total_pages,
            "promo_code": promo,
            "raw_spend": raw_total,
            "discount_amount": round(raw_total - net_spend, 2),
            "net_spend": net_spend,
        })


@app.route("/api/finops/credit", methods=["POST"])
def api_finops_credit():
    code = str((request.json or {}).get("code") or "").strip().upper()
    with _LOCK:
        if code == "CLOUD20":
            _STATE["promo_code"] = "CLOUD20"
            _log_audit("operator@aethergrid.io", "finops.credit.apply", "CLOUD20", "Applied 20% Reserved Instance credit")
            return jsonify({"success": True, "message": "Applied CLOUD20 (20% RI Credit)."})
        if code == "LEGACY10":
            return jsonify({"success": False, "error": "Enterprise code LEGACY10 expired Q3 2026."}), 400
        return jsonify({"success": False, "error": f"Unknown enterprise credit code '{code}'."}), 400


@app.route("/api/finops/recommendations/<rid>/apply", methods=["POST"])
def api_finops_apply_rec(rid: str):
    with _LOCK:
        rec = next((r for r in _STATE["recommendations"] if r["id"] == rid), None)
        if not rec:
            return jsonify({"success": False, "error": "Recommendation not found."}), 404
        if rec["applied"]:
            return jsonify({"success": False, "error": "Recommendation already applied."}), 400
        rec["applied"] = True
        for b in _STATE["budgets"]:
            if b["category"] == rec["category"]:
                b["spend"] = round(max(0.0, b["spend"] - rec["monthly_savings"]), 2)
        _log_audit("operator@aethergrid.io", "finops.rightsize", rec["id"], f"Saved ${rec['monthly_savings']:.0f}/mo ({rec['title']})")
        return jsonify({"success": True, "recommendation": deepcopy(rec)})


@app.route("/api/finops/budgets", methods=["PATCH"])
def api_finops_budgets_update():
    data = request.json or {}
    bid = str(data.get("id") or "")
    cap = float(data.get("allocated") or 0)
    if cap < 500:
        return jsonify({"success": False, "error": "Budget cap must be at least $500."}), 400
    with _LOCK:
        b = next((x for x in _STATE["budgets"] if x["id"] == bid), None)
        if not b:
            return jsonify({"success": False, "error": "Budget category not found."}), 404
        b["allocated"] = round(cap, 2)
        _log_audit("operator@aethergrid.io", "finops.budget.cap", b["category"], f"Updated monthly cap to ${cap:,.2f}")
        return jsonify({"success": True, "budget": deepcopy(b)})


@app.route("/api/finops/invoices/<iid>/dispute", methods=["POST"])
def api_finops_invoice_dispute(iid: str):
    reason = str((request.json or {}).get("reason") or "").strip()
    if len(reason) < 6:
        return jsonify({"success": False, "error": "Please provide a dispute reason (min 6 chars)."}), 400
    with _LOCK:
        inv = next((x for x in _STATE["invoices"] if x["id"] == iid), None)
        if not inv:
            return jsonify({"success": False, "error": "Invoice not found."}), 404
        inv["status"] = "Disputed"
        inv["dispute_reason"] = reason
        _log_audit("operator@aethergrid.io", "finops.invoice.dispute", inv["id"], reason)
        return jsonify({"success": True, "invoice": deepcopy(inv)})


@app.route("/api/incidents", methods=["GET", "POST"])
def api_incidents():
    if request.method == "GET":
        _maybe_delay()
        sev = str(request.args.get("severity") or "All").strip()
        q = str(request.args.get("q") or "").strip().lower()
        with _LOCK:
            rows = deepcopy(_STATE["incidents"])
        out = [
            i for i in rows
            if (sev == "All" or i["severity"].upper() == sev.upper())
            and (not q or q in i["title"].lower() or q in i["id"].lower() or q in i["cluster"].lower())
        ]
        return jsonify({"incidents": out})

    data = request.json or {}
    title = str(data.get("title") or "").strip()
    sev = str(data.get("severity") or "SEV-2").strip()
    cluster = str(data.get("cluster") or "nexus-prod-east-01").strip()
    owner = str(data.get("owner") or "Anya Verma").strip()
    summary = str(data.get("summary") or "").strip()
    if len(title) < 6 or len(summary) < 10:
        return jsonify({"success": False, "error": "Provide incident title (min 6 chars) and impact summary (min 10 chars)."}), 400
    with _LOCK:
        iid = f"INC-{900 + len(_STATE['incidents']) + 2}"
        rec = {
            "id": iid,
            "title": title,
            "severity": sev,
            "status": "Investigating",
            "cluster": cluster,
            "owner": owner,
            "sla_mins": 30 if sev == "SEV-1" else 120,
            "created_at": "Just now",
            "summary": summary,
            "updates": [],
        }
        _STATE["incidents"].insert(0, rec)
        _log_audit("operator@aethergrid.io", "incident.declare", iid, f"{sev} on {cluster}: {title}")
        return jsonify({"success": True, "incident": deepcopy(rec)})


@app.route("/api/incidents/<iid>", methods=["PATCH"])
def api_incident_patch(iid: str):
    data = request.json or {}
    with _LOCK:
        inc = next((x for x in _STATE["incidents"] if x["id"] == iid), None)
        if not inc:
            return jsonify({"success": False, "error": "Incident not found."}), 404
        if "status" in data and data["status"] in ("Open", "Investigating", "Mitigated", "Resolved"):
            inc["status"] = data["status"]
        if "severity" in data and data["severity"] in ("SEV-1", "SEV-2", "SEV-3"):
            inc["severity"] = data["severity"]
        if data.get("note"):
            inc["updates"].insert(0, {"author": "Incident Commander", "time": "Just now", "text": str(data["note"]).strip()})
        _log_audit("operator@aethergrid.io", "incident.update", inc["id"], f"status={inc['status']}, severity={inc['severity']}")
        return jsonify({"success": True, "incident": deepcopy(inc)})


@app.route("/api/briefings", methods=["GET"])
def api_briefings():
    with _LOCK:
        return jsonify({"briefings": deepcopy(_STATE["briefings"])})


@app.route("/api/briefings/<bid>/bookmark", methods=["POST"])
def api_briefing_bookmark(bid: str):
    with _LOCK:
        b = next((x for x in _STATE["briefings"] if x["id"] == bid), None)
        if not b:
            return jsonify({"success": False, "error": "Briefing not found."}), 404
        b["bookmarked"] = not b["bookmarked"]
        _log_audit("operator@aethergrid.io", "briefing.bookmark", b["id"], f"bookmarked={b['bookmarked']}")
        return jsonify({"success": True, "briefing": deepcopy(b)})


@app.route("/api/team", methods=["GET", "POST"])
def api_team():
    if request.method == "GET":
        with _LOCK:
            return jsonify({"members": deepcopy(_STATE["team"])})
    data = request.json or {}
    name = str(data.get("name") or "").strip()
    email = str(data.get("email") or "").strip()
    role = str(data.get("role") or "Developer").strip()
    team = str(data.get("team") or "Core SRE").strip()
    if len(name) < 2 or "@" not in email:
        return jsonify({"success": False, "error": "Valid member name and email are required."}), 400
    with _LOCK:
        if any(m["email"].lower() == email.lower() for m in _STATE["team"]):
            return jsonify({"success": False, "error": "Member email already exists."}), 400
        rec = {
            "id": f"mem-{len(_STATE['team']) + 1}",
            "name": name,
            "email": email,
            "role": role if role in ("Owner", "SRE Admin", "Developer", "Auditor") else "Developer",
            "active": True,
            "team": team,
        }
        _STATE["team"].append(rec)
        _log_audit("operator@aethergrid.io", "rbac.member.invite", email, f"role={rec['role']}, team={team}")
        return jsonify({"success": True, "member": deepcopy(rec)})


@app.route("/api/team/<mid>", methods=["PATCH"])
def api_team_patch(mid: str):
    data = request.json or {}
    with _LOCK:
        m = next((x for x in _STATE["team"] if x["id"] == mid), None)
        if not m:
            return jsonify({"success": False, "error": "Member not found."}), 404
        if "role" in data and data["role"] in ("Owner", "SRE Admin", "Developer", "Auditor"):
            m["role"] = data["role"]
        if "active" in data:
            m["active"] = bool(data["active"])
        _log_audit("operator@aethergrid.io", "rbac.member.update", m["email"], f"role={m['role']}, active={m['active']}")
        return jsonify({"success": True, "member": deepcopy(m)})


@app.route("/api/tokens", methods=["GET", "POST"])
def api_tokens():
    if request.method == "GET":
        with _LOCK:
            return jsonify({"tokens": deepcopy(_STATE["tokens"])})
    data = request.json or {}
    name = str(data.get("name") or "").strip()
    expiry = str(data.get("expiry") or "90d").strip()
    scopes = [str(s) for s in (data.get("scopes") or []) if s]
    if len(name) < 3 or not scopes:
        return jsonify({"success": False, "error": "Token name (min 3 chars) and at least one scope are required."}), 400
    raw_secret = f"ag_live_{secrets.token_hex(12)}"
    with _LOCK:
        rec = {
            "id": f"tok-{100 + len(_STATE['tokens']) + 1}",
            "name": name,
            "prefix": f"{raw_secret[:12]}...{raw_secret[-4:]}",
            "scopes": scopes,
            "expiry": expiry,
            "created_at": time.strftime("%Y-%m-%d"),
            "revoked": False,
        }
        _STATE["tokens"].insert(0, rec)
        _log_audit("operator@aethergrid.io", "token.create", name, f"scopes={','.join(scopes)}, expiry={expiry}")
        return jsonify({"success": True, "token": deepcopy(rec), "secret_once": raw_secret})


@app.route("/api/tokens/<tid>/revoke", methods=["POST"])
def api_token_revoke(tid: str):
    with _LOCK:
        tok = next((x for x in _STATE["tokens"] if x["id"] == tid), None)
        if not tok:
            return jsonify({"success": False, "error": "Token not found."}), 404
        tok["revoked"] = True
        _log_audit("operator@aethergrid.io", "token.revoke", tok["name"], f"Revoked {tok['id']}")
        return jsonify({"success": True, "token": deepcopy(tok)})


@app.route("/api/audit", methods=["GET"])
def api_audit():
    q = str(request.args.get("q") or "").strip().lower()
    with _LOCK:
        rows = deepcopy(_STATE["audit_log"])
    if q:
        rows = [r for r in rows if q in r["action"].lower() or q in r["target"].lower() or q in r["detail"].lower()]
    return jsonify({"audit_log": rows})


@app.route("/api/notifications", methods=["GET"])
def api_notifications():
    with _LOCK:
        unread = sum(1 for n in _STATE["notifications"] if not n["read"])
        return jsonify({"notifications": deepcopy(_STATE["notifications"]), "unread_count": unread})


@app.route("/api/notifications/read_all", methods=["POST"])
def api_notifications_read_all():
    with _LOCK:
        for n in _STATE["notifications"]:
            n["read"] = True
        return jsonify({"success": True, "unread_count": 0})


def create_server(port: int = 5199):
    from tests.complex_testbed_site.media_gen import ensure_complex_media
    ensure_complex_media(MEDIA_DIR)
    from werkzeug.serving import make_server
    return make_server("127.0.0.1", int(port), app, threaded=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AetherGrid Complex Real-World Benchmark Website")
    parser.add_argument("--port", type=int, default=5199)
    args = parser.parse_args()
    from tests.complex_testbed_site.media_gen import ensure_complex_media
    ensure_complex_media(MEDIA_DIR)
    print(f"AetherGrid Console running on http://127.0.0.1:{args.port}", flush=True)
    app.run(host="127.0.0.1", port=args.port, threaded=True, use_reloader=False)

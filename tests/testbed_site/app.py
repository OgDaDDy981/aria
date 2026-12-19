"""
NovaCloud Operations Hub & Hardware Storefront — Realistic Benchmark Website for ARIA.
Provides genuine multi-route SPA pages, REST JSON APIs, realistic async latency,
cart/promo/checkout persistence, ticket workflows, H.264/AAC MP4 media tutorials,
notifications, team RBAC admin, and deterministic state reset (`/api/reset`).
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from pathlib import Path
import threading
import time
import uuid

from flask import Flask, jsonify, render_template, request

BASE_DIR = Path(__file__).resolve().parent
MEDIA_DIR = BASE_DIR / "static" / "media"

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
)

_LOCK = threading.RLock()

_SEED_CATALOG = [
    {
        "id": "prd-dock-pro",
        "name": "NovaDock Thunderbolt 4 Pro",
        "sku": "ND-TB4-800",
        "category": "Hardware",
        "price": 249.00,
        "rating": 4.8,
        "reviews": 142,
        "stock": 14,
        "variants": ["Space Slate (96W)", "Silver Alloy (140W)"],
        "badge": "Best Seller",
        "summary": "Triple-display 8K/4K Thunderbolt 4 workstation hub with 2.5GbE and UHS-II SD.",
        "specs": {"Ports": "4x TB4, 3x USB-A, 2.5GbE", "Power": "Up to 140W PD", "Warranty": "3 Years"},
    },
    {
        "id": "prd-nvme-2tb",
        "name": "PulseDrive NVMe External SSD",
        "sku": "PD-NVME-2T",
        "category": "Storage",
        "price": 189.00,
        "rating": 4.9,
        "reviews": 318,
        "stock": 7,
        "variants": ["1TB Charcoal", "2TB Midnight", "4TB Studio"],
        "badge": "Fast Ship",
        "summary": "USB4 40Gbps rugged external SSD sustaining 3,100 MB/s read/write for local models.",
        "specs": {"Interface": "USB4 / TB3", "Speed": "3100 MB/s", "Enclosure": "CNC Aluminum"},
    },
    {
        "id": "prd-key-mech",
        "name": "Tactile75 Silent Mechanical Keyboard",
        "sku": "TK-75-SIL",
        "category": "Peripherals",
        "price": 139.00,
        "rating": 4.6,
        "reviews": 89,
        "stock": 5,
        "variants": ["Linear Silent (Obsidian)", "Tactile Brown (Chalk)"],
        "badge": "New",
        "summary": "75% gasket-mount wireless mechanical keyboard with dual BT5 + 2.4GHz + USB-C.",
        "specs": {"Switches": "Hot-swap 5-pin", "Battery": "4000 mAh", "Layout": "84-Key ANSI"},
    },
    {
        "id": "prd-anc-studio",
        "name": "AeroWave ANC Studio Headphones",
        "sku": "AW-ANC-PRO",
        "category": "Audio",
        "price": 279.00,
        "rating": 4.7,
        "reviews": 204,
        "stock": 0,
        "variants": ["Graphite Matte", "Warm Ivory"],
        "badge": "Out of Stock",
        "summary": "48dB hybrid ANC over-ear studio headphones with lossless USB-C DAC mode.",
        "specs": {"Battery": "45 Hours", "Drivers": "40mm Beryllium", "Weight": "248g"},
    },
    {
        "id": "prd-oled-27",
        "name": "PrismView 27 4K Reference Monitor",
        "sku": "PV-27-4K",
        "category": "Monitors",
        "price": 549.00,
        "rating": 4.9,
        "reviews": 67,
        "stock": 3,
        "variants": ["Standard Stand", "Ergo Gas-Spring Arm"],
        "badge": "Pro Pick",
        "summary": "Factory-calibrated 99% DCI-P3 IPS Black panel with KVM switch and 90W USB-C.",
        "specs": {"Panel": "27-in 3840x2160", "Contrast": "2000:1 IPS Black", "KVM": "Built-in Dual Host"},
    },
    {
        "id": "prd-mic-usb",
        "name": "ClearCast Dynamic USB/XLR Mic",
        "sku": "CC-DYN-02",
        "category": "Audio",
        "price": 119.00,
        "rating": 4.5,
        "reviews": 113,
        "stock": 19,
        "variants": ["Charcoal Desk Kit", "Charcoal Boom Kit"],
        "badge": "Value",
        "summary": "Cardioid broadcast microphone with onboard preamp DSP for local voice workflows.",
        "specs": {"Capsules": "Dynamic Cardioid", "Outputs": "USB-C + XLR", "Monitoring": "Zero-latency 3.5mm"},
    },
    {
        "id": "prd-mouse-ergo",
        "name": "GlidePro 8K Ergonomic Mouse",
        "sku": "GP-8K-ERG",
        "category": "Peripherals",
        "price": 79.00,
        "rating": 4.4,
        "reviews": 156,
        "stock": 22,
        "variants": ["Matte Black", "Frost Gray"],
        "badge": "",
        "summary": "68g sculpted wireless productivity mouse with mag-wheel infinite scroll.",
        "specs": {"Sensor": "26,000 DPI Optical", "Polling": "1000Hz / 4000Hz", "Weight": "68g"},
    },
    {
        "id": "prd-nas-mini",
        "name": "VaultMini 4-Bay Quiet NAS",
        "sku": "VM-4B-NAS",
        "category": "Storage",
        "price": 399.00,
        "rating": 4.7,
        "reviews": 41,
        "stock": 2,
        "variants": ["Diskless Chassis", "Chassis + 10GbE NIC"],
        "badge": "Low Stock",
        "summary": "Whisper-quiet 4-bay NVMe/SATA home lab NAS for offline dataset backups.",
        "specs": {"Bays": "4x 3.5/2.5 + 2x M.2", "Network": "Dual 2.5GbE", "Noise": "19 dBA"},
    },
]

_SEED_ORDERS = [
    {
        "id": "ORD-4821",
        "created_at": "2026-12-12 10:14",
        "customer_name": "Aarav Sharma",
        "email": "aarav@novacloud.local",
        "shipping_address": "420 Tech Park Blvd, Pune",
        "shipping_method": "standard",
        "status": "Delivered",
        "items": [{"product_id": "prd-dock-pro", "name": "NovaDock Thunderbolt 4 Pro", "variant": "Space Slate (96W)", "qty": 1, "unit_price": 249.0}],
        "discount": 0.0,
        "shipping_cost": 0.0,
        "total": 249.0,
        "promo_code": "",
    },
    {
        "id": "ORD-4895",
        "created_at": "2026-12-17 16:40",
        "customer_name": "Aarav Sharma",
        "email": "aarav@novacloud.local",
        "shipping_address": "420 Tech Park Blvd, Pune",
        "shipping_method": "express",
        "status": "Pending",
        "items": [{"product_id": "prd-mouse-ergo", "name": "GlidePro 8K Ergonomic Mouse", "variant": "Matte Black", "qty": 2, "unit_price": 79.0}],
        "discount": 23.70,
        "shipping_cost": 18.0,
        "total": 152.30,
        "promo_code": "NOVA15",
    },
]

_SEED_TICKETS = [
    {
        "id": "TKT-101",
        "subject": "Firmware update stalls at 84% over USB hub",
        "category": "Hardware",
        "priority": "High",
        "status": "Open",
        "order_id": "ORD-4821",
        "created_at": "2026-12-16 09:30",
        "description": "Updating Dock Pro firmware behind secondary passive hub fails verification.",
        "replies": [
            {"author": "Support Bot", "time": "2026-12-16 09:35", "text": "Connect directly to host Thunderbolt port and retry updater v2.4."},
        ],
    },
    {
        "id": "TKT-102",
        "subject": "Request VAT invoice PDF for December order",
        "category": "Billing",
        "priority": "Low",
        "status": "Resolved",
        "order_id": "ORD-4821",
        "created_at": "2026-12-13 14:10",
        "description": "Need tax invoice copy for accounting portal.",
        "replies": [
            {"author": "Billing Desk", "time": "2026-12-13 15:02", "text": "Attached PDF statement under Orders -> View Invoice."},
        ],
    },
    {
        "id": "TKT-103",
        "subject": "Monitor KVM auto-switch hotkey latency",
        "category": "Software",
        "priority": "Medium",
        "status": "In Progress",
        "order_id": "",
        "created_at": "2026-12-17 11:20",
        "description": "Switching from macOS host to Windows 11 laptop takes 4 seconds.",
        "replies": [],
    },
]

_SEED_MEDIA = [
    {
        "id": "vid-workspace-tour",
        "title": "NovaCloud Workspace Onboarding & Ordering Flow",
        "category": "Onboarding",
        "duration_label": "0:12",
        "duration_s": 12.0,
        "video_url": "/static/media/workspace-tour.mp4",
        "description": "Walkthrough covering hardware filtering, variant selection, NOVA15 coupon checkout, and ticket tracking.",
        "views": 1284,
        "likes": 94,
        "chapters": [
            {"time": 0.0, "label": "0:00 Workspace Overview"},
            {"time": 4.0, "label": "0:04 Cart & Coupon Flow"},
            {"time": 8.0, "label": "0:08 Support Escalation"},
        ],
        "transcript": "00:00 Welcome to NovaCloud Suite. Navigate the storefront using category filters and price sliders. 00:04 Open a product modal, pick a hardware variant, and apply promo code NOVA15 inside the cart drawer. 00:08 Track your order ID or escalate an issue from the Support Desk tab.",
    },
    {
        "id": "vid-analytics-deepdive",
        "title": "Latency Telemetry & Team RBAC Deep Dive",
        "category": "Operations",
        "duration_label": "0:12",
        "duration_s": 12.0,
        "video_url": "/static/media/analytics-deepdive.mp4",
        "description": "How operations engineers filter alert streams, audit latency percentiles, and adjust Admin/Editor roles.",
        "views": 842,
        "likes": 61,
        "chapters": [
            {"time": 0.0, "label": "0:00 Metric Definitions"},
            {"time": 4.0, "label": "0:04 Filtering Alerts"},
            {"time": 8.0, "label": "0:08 Role RBAC Controls"},
        ],
        "transcript": "00:00 Monitor P95 response latencies across storage and hub SKUs. 00:04 Use severity filters in Support Desk to prioritize urgent incidents. 00:08 Manage Viewer, Editor, and Admin access inside Team Admin.",
    },
]

_SEED_TEAM = [
    {"id": "usr-1", "name": "Priya Nair", "email": "priya@novacloud.local", "role": "Admin", "active": True, "department": "Platform Ops"},
    {"id": "usr-2", "name": "Rohan Mehta", "email": "rohan@novacloud.local", "role": "Editor", "active": True, "department": "Hardware QA"},
    {"id": "usr-3", "name": "Maya Kapoor", "email": "maya@novacloud.local", "role": "Viewer", "active": True, "department": "Finance"},
    {"id": "usr-4", "name": "Kabir Joshi", "email": "kabir@novacloud.local", "role": "Editor", "active": False, "department": "Support"},
]

_SEED_NOTIFICATIONS = [
    {"id": "ntf-1", "title": "Stock alert: VaultMini NAS only 2 units left", "read": False, "time": "12m ago"},
    {"id": "ntf-2", "title": "Order ORD-4895 awaiting warehouse dispatch", "read": False, "time": "1h ago"},
    {"id": "ntf-3", "title": "Ticket TKT-101 updated with USB hub advisory", "read": False, "time": "3h ago"},
]

_STATE: dict = {}


def reset_state() -> None:
    with _LOCK:
        _STATE.clear()
        _STATE.update({
            "catalog": deepcopy(_SEED_CATALOG),
            "cart": [],
            "promo_code": "",
            "orders": deepcopy(_SEED_ORDERS),
            "tickets": deepcopy(_SEED_TICKETS),
            "media": deepcopy(_SEED_MEDIA),
            "team": deepcopy(_SEED_TEAM),
            "notifications": deepcopy(_SEED_NOTIFICATIONS),
        })


reset_state()


def _maybe_delay() -> None:
    raw = request.args.get("delay_ms")
    ms = int(raw) if (raw and raw.isdigit()) else 80
    if ms > 0:
        time.sleep(min(ms, 1500) / 1000.0)


def _cart_totals() -> dict:
    items = _STATE["cart"]
    subtotal = round(sum(float(it["unit_price"]) * int(it["qty"]) for it in items), 2)
    promo = str(_STATE.get("promo_code") or "").strip().upper()
    discount = round(subtotal * 0.15, 2) if promo == "NOVA15" else 0.0
    total = round(max(0.0, subtotal - discount), 2)
    return {
        "items": deepcopy(items),
        "count": sum(int(it["qty"]) for it in items),
        "promo_code": promo,
        "subtotal": subtotal,
        "discount": discount,
        "total": total,
    }


@app.route("/")
@app.route("/orders")
@app.route("/support")
@app.route("/media")
@app.route("/team")
def index():
    return render_template("index.html")


@app.route("/api/health", methods=["GET"])
def api_health():
    return jsonify({"ok": True, "service": "NovaCloud Testbed", "orders": len(_STATE["orders"]), "tickets": len(_STATE["tickets"])})


@app.route("/api/reset", methods=["POST"])
def api_reset():
    reset_state()
    return jsonify({"success": True, "message": "Testbed state reset to clean seed."})


@app.route("/api/catalog", methods=["GET"])
def api_catalog():
    _maybe_delay()
    q = str(request.args.get("q") or "").strip().lower()
    cat = str(request.args.get("category") or "All").strip()
    max_price = float(request.args.get("max_price") or 10000)
    in_stock = str(request.args.get("in_stock") or "0").lower() in ("1", "true")
    sort_by = str(request.args.get("sort") or "featured").strip()
    page = max(1, int(request.args.get("page") or 1))
    per_page = max(1, min(12, int(request.args.get("per_page") or 6)))

    with _LOCK:
        items = deepcopy(_STATE["catalog"])

    filtered = []
    for p in items:
        if q and (q not in p["name"].lower() and q not in p["summary"].lower() and q not in p["sku"].lower() and q not in p["category"].lower()):
            continue
        if cat != "All" and p["category"].lower() != cat.lower():
            continue
        if float(p["price"]) > max_price:
            continue
        if in_stock and int(p["stock"]) <= 0:
            continue
        filtered.append(p)

    if sort_by == "price_asc":
        filtered.sort(key=lambda x: x["price"])
    elif sort_by == "price_desc":
        filtered.sort(key=lambda x: -x["price"])
    elif sort_by == "rating":
        filtered.sort(key=lambda x: (-x["rating"], -x["reviews"]))

    total = len(filtered)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, total_pages)
    start = (page - 1) * per_page
    return jsonify({
        "items": filtered[start:start + per_page],
        "total": total,
        "page": page,
        "total_pages": total_pages,
        "categories": ["All", "Hardware", "Storage", "Peripherals", "Audio", "Monitors"],
    })


@app.route("/api/cart", methods=["GET"])
def api_get_cart():
    with _LOCK:
        return jsonify(_cart_totals())


@app.route("/api/cart/add", methods=["POST"])
def api_cart_add():
    data = request.json or {}
    pid = str(data.get("product_id") or "")
    variant = str(data.get("variant") or "").strip()
    qty = max(1, int(data.get("qty") or 1))
    with _LOCK:
        prod = next((p for p in _STATE["catalog"] if p["id"] == pid), None)
        if not prod:
            return jsonify({"success": False, "error": "Product not found."}), 404
        if int(prod["stock"]) <= 0:
            return jsonify({"success": False, "error": f"'{prod['name']}' is out of stock."}), 400
        if not variant or variant not in prod["variants"]:
            return jsonify({"success": False, "error": "Please select a valid variant before adding to cart."}), 400
        existing = next((c for c in _STATE["cart"] if c["product_id"] == pid and c["variant"] == variant), None)
        cur_qty = existing["qty"] if existing else 0
        if cur_qty + qty > int(prod["stock"]):
            return jsonify({"success": False, "error": f"Only {prod['stock']} unit(s) available in stock."}), 400
        if existing:
            existing["qty"] += qty
        else:
            _STATE["cart"].append({
                "product_id": pid,
                "name": prod["name"],
                "variant": variant,
                "unit_price": float(prod["price"]),
                "qty": qty,
            })
        return jsonify({"success": True, "cart": _cart_totals()})


@app.route("/api/cart/update", methods=["POST"])
def api_cart_update():
    data = request.json or {}
    pid = str(data.get("product_id") or "")
    variant = str(data.get("variant") or "")
    qty = int(data.get("qty") or 0)
    with _LOCK:
        if qty <= 0:
            _STATE["cart"] = [c for c in _STATE["cart"] if not (c["product_id"] == pid and c["variant"] == variant)]
        else:
            prod = next((p for p in _STATE["catalog"] if p["id"] == pid), None)
            max_s = int(prod["stock"]) if prod else 99
            for c in _STATE["cart"]:
                if c["product_id"] == pid and c["variant"] == variant:
                    c["qty"] = min(max_s, qty)
        return jsonify({"success": True, "cart": _cart_totals()})


@app.route("/api/cart/promo", methods=["POST"])
def api_cart_promo():
    code = str((request.json or {}).get("code") or "").strip().upper()
    with _LOCK:
        if not code:
            _STATE["promo_code"] = ""
            return jsonify({"success": True, "message": "Promo cleared.", "cart": _cart_totals()})
        if code == "NOVA15":
            _STATE["promo_code"] = "NOVA15"
            return jsonify({"success": True, "message": "Applied NOVA15 (15% off subtotal).", "cart": _cart_totals()})
        if code == "EXPIRED20":
            return jsonify({"success": False, "error": "Promo code EXPIRED20 has expired."}), 400
        return jsonify({"success": False, "error": f"Invalid promo code '{code}'."}), 400


@app.route("/api/checkout", methods=["POST"])
def api_checkout():
    _maybe_delay()
    data = request.json or {}
    name = str(data.get("customer_name") or "").strip()
    email = str(data.get("email") or "").strip()
    address = str(data.get("shipping_address") or "").strip()
    method = str(data.get("shipping_method") or "standard").strip().lower()

    if len(name) < 2:
        return jsonify({"success": False, "error": "Full name is required."}), 400
    if "@" not in email or "." not in email.split("@")[-1]:
        return jsonify({"success": False, "error": "Enter a valid email address."}), 400
    if len(address) < 6:
        return jsonify({"success": False, "error": "Shipping address must be at least 6 characters."}), 400

    with _LOCK:
        totals = _cart_totals()
        if not totals["items"]:
            return jsonify({"success": False, "error": "Your cart is empty."}), 400
        ship_cost = 18.0 if method == "express" else 0.0
        final_total = round(totals["total"] + ship_cost, 2)
        order_id = f"ORD-{5000 + len(_STATE['orders']) + 1}"
        # Decrement inventory safely
        for item in totals["items"]:
            for prod in _STATE["catalog"]:
                if prod["id"] == item["product_id"]:
                    prod["stock"] = max(0, int(prod["stock"]) - int(item["qty"]))
        order = {
            "id": order_id,
            "created_at": time.strftime("%Y-%m-%d %H:%M"),
            "customer_name": name,
            "email": email,
            "shipping_address": address,
            "shipping_method": method,
            "status": "Pending",
            "items": totals["items"],
            "discount": totals["discount"],
            "shipping_cost": ship_cost,
            "total": final_total,
            "promo_code": totals["promo_code"],
        }
        _STATE["orders"].insert(0, order)
        _STATE["cart"] = []
        _STATE["promo_code"] = ""
        _STATE["notifications"].insert(0, {
            "id": f"ntf-{uuid.uuid4().hex[:6]}",
            "title": f"Order {order_id} placed (${final_total:.2f})",
            "read": False,
            "time": "Just now",
        })
        return jsonify({"success": True, "order": order, "cart": _cart_totals()})


@app.route("/api/orders", methods=["GET"])
def api_orders():
    with _LOCK:
        return jsonify({"orders": deepcopy(_STATE["orders"])})


@app.route("/api/orders/<oid>/cancel", methods=["POST"])
def api_order_cancel(oid: str):
    with _LOCK:
        ord_obj = next((o for o in _STATE["orders"] if o["id"] == oid), None)
        if not ord_obj:
            return jsonify({"success": False, "error": "Order not found."}), 404
        if ord_obj["status"] != "Pending":
            return jsonify({"success": False, "error": f"Cannot cancel order in '{ord_obj['status']}' status."}), 400
        ord_obj["status"] = "Cancelled"
        return jsonify({"success": True, "order": deepcopy(ord_obj)})


@app.route("/api/tickets", methods=["GET", "POST"])
def api_tickets():
    if request.method == "GET":
        status_f = str(request.args.get("status") or "All").strip()
        prio_f = str(request.args.get("priority") or "All").strip()
        q = str(request.args.get("q") or "").strip().lower()
        with _LOCK:
            rows = deepcopy(_STATE["tickets"])
        out = []
        for t in rows:
            if status_f != "All" and t["status"].lower() != status_f.lower():
                continue
            if prio_f != "All" and t["priority"].lower() != prio_f.lower():
                continue
            if q and q not in t["subject"].lower() and q not in t["description"].lower() and q not in t["id"].lower():
                continue
            out.append(t)
        return jsonify({"tickets": out})

    data = request.json or {}
    subj = str(data.get("subject") or "").strip()
    cat = str(data.get("category") or "Hardware").strip()
    prio = str(data.get("priority") or "Medium").strip()
    desc = str(data.get("description") or "").strip()
    order_id = str(data.get("order_id") or "").strip()
    if len(subj) < 5:
        return jsonify({"success": False, "error": "Subject must be at least 5 characters."}), 400
    if len(desc) < 10:
        return jsonify({"success": False, "error": "Description must be at least 10 characters."}), 400
    with _LOCK:
        tid = f"TKT-{100 + len(_STATE['tickets']) + 1}"
        rec = {
            "id": tid,
            "subject": subj,
            "category": cat,
            "priority": prio,
            "status": "Open",
            "order_id": order_id,
            "created_at": time.strftime("%Y-%m-%d %H:%M"),
            "description": desc,
            "replies": [],
        }
        _STATE["tickets"].insert(0, rec)
        return jsonify({"success": True, "ticket": rec})


@app.route("/api/tickets/<tid>/reply", methods=["POST"])
def api_ticket_reply(tid: str):
    txt = str((request.json or {}).get("text") or "").strip()
    if not txt:
        return jsonify({"success": False, "error": "Reply text cannot be empty."}), 400
    with _LOCK:
        t = next((x for x in _STATE["tickets"] if x["id"] == tid), None)
        if not t:
            return jsonify({"success": False, "error": "Ticket not found."}), 404
        t["replies"].append({"author": "Workspace Admin", "time": time.strftime("%Y-%m-%d %H:%M"), "text": txt})
        if t["status"] == "Open":
            t["status"] = "In Progress"
        return jsonify({"success": True, "ticket": deepcopy(t)})


@app.route("/api/tickets/<tid>/resolve", methods=["POST"])
def api_ticket_resolve(tid: str):
    with _LOCK:
        t = next((x for x in _STATE["tickets"] if x["id"] == tid), None)
        if not t:
            return jsonify({"success": False, "error": "Ticket not found."}), 404
        t["status"] = "Resolved"
        return jsonify({"success": True, "ticket": deepcopy(t)})


@app.route("/api/media", methods=["GET"])
def api_media():
    q = str(request.args.get("q") or "").strip().lower()
    with _LOCK:
        items = deepcopy(_STATE["media"])
    if q:
        items = [m for m in items if q in m["title"].lower() or q in m["description"].lower() or q in m["category"].lower()]
    return jsonify({"media": items})


@app.route("/api/media/<mid>/like", methods=["POST"])
def api_media_like(mid: str):
    with _LOCK:
        m = next((x for x in _STATE["media"] if x["id"] == mid), None)
        if not m:
            return jsonify({"success": False, "error": "Video not found."}), 404
        m["likes"] += 1
        return jsonify({"success": True, "media": deepcopy(m)})


@app.route("/api/team", methods=["GET", "POST"])
def api_team():
    if request.method == "GET":
        with _LOCK:
            return jsonify({"members": deepcopy(_STATE["team"])})
    data = request.json or {}
    name = str(data.get("name") or "").strip()
    email = str(data.get("email") or "").strip()
    role = str(data.get("role") or "Viewer").strip()
    dept = str(data.get("department") or "Engineering").strip()
    if len(name) < 2 or "@" not in email:
        return jsonify({"success": False, "error": "Valid member name and email are required."}), 400
    with _LOCK:
        if any(m["email"].lower() == email.lower() for m in _STATE["team"]):
            return jsonify({"success": False, "error": "A member with this email already exists."}), 400
        member = {
            "id": f"usr-{len(_STATE['team']) + 1}",
            "name": name,
            "email": email,
            "role": role if role in ("Admin", "Editor", "Viewer") else "Viewer",
            "active": True,
            "department": dept,
        }
        _STATE["team"].append(member)
        return jsonify({"success": True, "member": member})


@app.route("/api/team/<uid>", methods=["PATCH"])
def api_team_update(uid: str):
    data = request.json or {}
    with _LOCK:
        m = next((x for x in _STATE["team"] if x["id"] == uid), None)
        if not m:
            return jsonify({"success": False, "error": "Member not found."}), 404
        if "role" in data and data["role"] in ("Admin", "Editor", "Viewer"):
            m["role"] = data["role"]
        if "active" in data:
            m["active"] = bool(data["active"])
        return jsonify({"success": True, "member": deepcopy(m)})


@app.route("/api/notifications", methods=["GET"])
def api_notifications():
    with _LOCK:
        unread = sum(1 for n in _STATE["notifications"] if not n["read"])
        return jsonify({"notifications": deepcopy(_STATE["notifications"]), "unread_count": unread})


@app.route("/api/notifications/read_all", methods=["POST"])
def api_notifications_read():
    with _LOCK:
        for n in _STATE["notifications"]:
            n["read"] = True
        return jsonify({"success": True, "unread_count": 0})


def create_server(port: int = 5188):
    from tests.testbed_site.media_gen import ensure_testbed_media
    ensure_testbed_media(MEDIA_DIR)
    from werkzeug.serving import make_server
    return make_server("127.0.0.1", int(port), app, threaded=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NovaCloud Benchmark Testbed Website")
    parser.add_argument("--port", type=int, default=5188)
    args = parser.parse_args()
    from tests.testbed_site.media_gen import ensure_testbed_media
    ensure_testbed_media(MEDIA_DIR)
    print(f"NovaCloud Testbed running on http://127.0.0.1:{args.port}", flush=True)
    app.run(host="127.0.0.1", port=args.port, threaded=True, use_reloader=False)

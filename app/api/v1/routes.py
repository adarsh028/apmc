"""REST API v1 endpoints. Web pages and the API share the same service layer."""
from datetime import datetime

from flask import abort, current_app, g, jsonify, render_template_string, request

from app.api.v1 import api_bp
from app.api.v1.auth import api_auth, rate_key, resolve_principal
from app.extensions import db, limiter
from app.models import (
    Auction,
    Commodity,
    ProduceLot,
    ReportRecord,
    SaleOrder,
    SealEvent,
    Shipment,
    TrackingPoint,
)
from app.models.auction import AuctionStatus
from app.services import (
    apikey_service,
    auction_service,
    ledger_service,
    payment_service,
    produce_service,
    quality_service,
    report_service,
    sale_service,
    seal_service,
    shipment_service,
)
from app.services.errors import NotFound, PermissionDenied, ServiceError, ValidationError
from app.utils.helpers import parse_date, utcnow

LIMIT = "120 per minute"


# ------------------------------------------------------------------ helpers
def ok(data, status=200):
    return jsonify(data), status


def _page(query, serializer):
    page = max(1, request.args.get("page", 1, type=int))
    per = max(1, min(100, request.args.get("per_page", 20, type=int)))
    total = query.order_by(None).count()
    items = query.limit(per).offset((page - 1) * per).all()
    return {"items": [serializer(x) for x in items], "page": page, "per_page": per, "total": total,
            "pages": max(1, (total + per - 1) // per)}


def _body():
    data = request.get_json(silent=True)
    if data is None:
        data = request.form.to_dict()
    return data or {}


def _commit(fn, status=200):
    try:
        out = fn()
        db.session.commit()
        return ok(out, status)
    except ServiceError as e:
        db.session.rollback()
        return jsonify({"error": e.code, "message": e.message, "details": e.details,
                        "failed_guards": getattr(e, "failed_guards", [])}), e.status_code


def lot_json(lot):
    return {"lot_no": lot.lot_no, "status": lot.status, "farmer_code": lot.farmer.farmer_code,
            "apmc": lot.apmc.code, "commodity": lot.commodity.code, "variety": lot.variety.name if lot.variety else None,
            "declared_qty": float(lot.declared_qty), "net_qty": float(lot.net_qty) if lot.net_qty is not None else None,
            "unit": lot.unit, "grade": lot.grade.code if lot.grade else None,
            "harvest_date": lot.harvest_date.isoformat() if lot.harvest_date else None,
            "source": {"lat": lot.source_lat, "lng": lot.source_lng},
            "seal_id": lot.active_seal.seal_id if lot.active_seal else None,
            "created_at": lot.created_at.isoformat()}


def seal_json(s, detail=False):
    out = {"seal_id": s.seal_id, "uid": s.uid_code, "encoding": s.encoding, "status": s.status, "lot_no": s.lot.lot_no,
           "apmc": s.apmc.code, "commodity": s.lot.commodity.code, "payload_hash": s.payload_hash, "key_id": s.key_id,
           "ledger_ref": s.ledger_ref, "issued_at": s.created_at.isoformat(),
           "verify_url": seal_service.verify_url(s)}
    if detail:
        import json

        out["payload"] = json.loads(s.payload_json)
        out["signature"] = s.signature
        out["integrity"] = seal_service.integrity(s)
        out["events"] = [{"type": e.event_type, "from": e.from_status, "to": e.to_status, "at": e.created_at.isoformat(),
                          "location": e.location_label, "validation": e.validation,
                          "ledger_seq": e.ledger_entry.seq if e.ledger_entry else None}
                         for e in s.events.order_by(SealEvent.id)]
    return out


def order_json(o):
    return {"order_no": o.order_no, "status": o.status, "auction_no": o.auction.auction_no, "lot_no": o.lot.lot_no,
            "seal_id": o.seal.seal_id, "farmer_code": o.farmer.farmer_code, "buyer_code": o.buyer.buyer_code,
            "commodity": o.commodity.code, "quantity": float(o.quantity), "unit": o.unit,
            "unit_price": float(o.unit_price), "gross_amount": float(o.gross_amount),
            "market_fee": float(o.market_fee), "statutory_charges": float(o.statutory_charges),
            "transport_charges": float(o.transport_charges), "buyer_payable": float(o.buyer_payable),
            "farmer_net": float(o.farmer_net), "payment_due_at": o.payment_due_at.isoformat() if o.payment_due_at else None,
            "contract_no": o.contract_no, "contract_hash": o.contract_hash, "created_at": o.created_at.isoformat()}


# ------------------------------------------------------------------ system
@api_bp.get("/health")
def health():
    try:
        db.session.execute(db.text("SELECT 1"))
        db_ok = True
    except Exception:  # noqa: BLE001
        db_ok = False
    return ok({"status": "ok" if db_ok else "degraded", "database": db_ok,
               "version": current_app.config["APP_VERSION"], "time": utcnow().isoformat() + "Z"},
              200 if db_ok else 503)


@api_bp.get("/me")
@limiter.limit(LIMIT, key_func=rate_key)
@api_auth("read")
def me():
    u = g.api_user
    return ok({"id": u.id, "username": u.username, "full_name": u.full_name, "role": u.role,
               "apmc": u.apmc.code if u.apmc else None,
               "party_code": getattr(u.party, "farmer_code", None) or getattr(u.party, "buyer_code", None)
               or getattr(u.party, "code", None),
               "scopes": (apikey_service.scopes_of(g.api_key) if g.api_key else ["session"]),
               "permissions": sorted(u.permissions())})


@api_bp.get("/commodities")
@limiter.limit(LIMIT, key_func=rate_key)
@api_auth("read")
def commodities():
    rows = Commodity.query.filter_by(active=True).order_by(Commodity.name).all()
    return ok({"items": [{"code": c.code, "name": c.name, "name_hi": c.name_hi, "name_mr": c.name_mr,
                          "unit": c.unit, "category": c.category, "msp": float(c.msp_per_unit) if c.msp_per_unit else None,
                          "varieties": [{"id": v.id, "name": v.name} for v in c.varieties],
                          "grades": [{"code": gr.code, "name": gr.name, "rank": gr.rank} for gr in c.grades],
                          "parameters": [{"code": p.code, "name": p.name, "unit": p.unit, "min": p.min_value,
                                          "max": p.max_value} for p in c.parameters]} for c in rows]})


# ------------------------------------------------------------------ lots
@api_bp.get("/lots")
@limiter.limit(LIMIT, key_func=rate_key)
@api_auth("read")
def lots():
    q = produce_service.visible_lots_query(g.api_user)
    if request.args.get("status"):
        q = q.filter(ProduceLot.status == request.args["status"].upper())
    if request.args.get("commodity"):
        q = q.join(Commodity, ProduceLot.commodity_id == Commodity.id).filter(Commodity.code == request.args["commodity"])
    return ok(_page(q.order_by(ProduceLot.id.desc()), lot_json))


@api_bp.get("/lots/<lot_no>")
@limiter.limit(LIMIT, key_func=rate_key)
@api_auth("read")
def lot_detail(lot_no):
    lot = produce_service.visible_lots_query(g.api_user).filter(ProduceLot.lot_no == lot_no).first()
    if lot is None:
        abort(404)
    out = lot_json(lot)
    out["history"] = [{"from": h.from_status, "to": h.to_status, "at": h.created_at.isoformat(), "note": h.note}
                      for h in lot.history]
    return ok(out)


@api_bp.post("/lots")
@limiter.limit("30 per minute", key_func=rate_key)
@api_auth("write", roles=["farmer"])
def lot_create():
    farmer = g.api_user.party
    if farmer is None:
        return jsonify({"error": "profile_missing", "message": "Farmer profile not found"}), 400
    b = _body()
    commodity = Commodity.query.filter_by(code=(b.get("commodity") or "").upper()).first()
    data = {
        "commodity_id": commodity.id if commodity else b.get("commodity_id"),
        "variety_id": b.get("variety_id"), "declared_qty": b.get("declared_qty"), "bags_count": b.get("bags_count"),
        "packaging_type": b.get("packaging_type"), "harvest_date": parse_date(b.get("harvest_date")),
        "expected_sale_date": parse_date(b.get("expected_sale_date")),
        "source_location_id": b.get("source_location_id"), "source_lat": b.get("lat"), "source_lng": b.get("lng"),
        "source_address": b.get("source_address"), "storage_condition": b.get("storage_condition"),
        "expected_price": b.get("expected_price"), "farmer_notes": b.get("notes"),
    }
    return _commit(lambda: lot_json(produce_service.create_lot(farmer, data, g.api_user, submit=bool(b.get("submit")))),
                   201)


# ------------------------------------------------------------------ seals
@api_bp.get("/seals/<seal_id>")
@limiter.limit(LIMIT, key_func=rate_key)
@api_auth("read")
def seal_detail(seal_id):
    s = seal_service.find(seal_id)
    if s is None:
        abort(404)
    return ok(seal_json(s, detail=True))


@api_bp.post("/seals/scan")
@limiter.limit("300 per minute", key_func=rate_key)
@api_auth("device")
def seal_scan():
    b = _body()
    sh = Shipment.query.filter_by(shipment_no=b.get("shipment_no")).first() if b.get("shipment_no") else None
    scan_type = (b.get("scan_type") or "VERIFY").upper()
    if scan_type not in ("VERIFY", "ATTACH", "PICKUP", "GATE", "CHECKPOINT", "DELIVERY"):
        return jsonify({"error": "invalid", "message": "Invalid scan_type"}), 422
    method = (b.get("method") or "QR").upper()

    def do():
        seal, sc = seal_service.scan(b.get("code"), scan_type, g.api_user, method,
                                     b.get("lat"), b.get("lng"), b.get("location"), b.get("hash"), shipment=sh)
        return {"result": sc.result, "detail": sc.detail, "scan_id": sc.id,
                "seal": seal_json(seal) if seal else None}

    return _commit(do)


# ------------------------------------------------------------------ auctions
def _buyer():
    b = g.api_user.party if g.api_user.role == "buyer" else None
    if b is None:
        raise PermissionDenied("Only registered buyers can bid")
    return b


@api_bp.get("/auctions")
@limiter.limit(LIMIT, key_func=rate_key)
@api_auth("read")
def auctions():
    q = Auction.query
    status = (request.args.get("status") or "").upper()
    if status:
        q = q.filter(Auction.status == status)
    u = g.api_user
    if u.apmc_id and u.role != "admin":
        q = q.filter(Auction.apmc_id == u.apmc_id)
    buyer = u.party if u.role == "buyer" else None

    def ser(a):
        out = auction_service.snapshot(a, buyer)
        out.pop("bids", None)
        out.update({"lot_no": a.lot.lot_no, "seal_id": a.seal.seal_id, "commodity": a.lot.commodity.code,
                    "grade": a.lot.grade.code if a.lot.grade else None, "quantity": float(a.quantity), "unit": a.unit})
        return out

    for a in q.filter(Auction.status.in_(AuctionStatus.OPEN_STATES)).all():
        auction_service.refresh_status(a)
    db.session.commit()
    return ok(_page(q.order_by(Auction.end_at.asc()), ser))


@api_bp.get("/auctions/<int:auction_id>")
@limiter.limit("300 per minute", key_func=rate_key)
@api_auth("read")
def auction_detail(auction_id):
    a = db.session.get(Auction, auction_id) or abort(404)
    auction_service.refresh_status(a)
    db.session.commit()
    buyer = g.api_user.party if g.api_user.role == "buyer" else None
    return ok(auction_service.snapshot(a, buyer))


@api_bp.post("/auctions/<int:auction_id>/bids")
@limiter.limit("60 per minute", key_func=rate_key)
@api_auth("write", roles=["buyer"])
def auction_bid(auction_id):
    a = db.session.get(Auction, auction_id) or abort(404)
    b = _body()

    def do():
        bid = auction_service.place_bid(a, _buyer(), b.get("amount"), g.api_user, message=b.get("message"))
        return {"bid_id": bid.id, "amount": float(bid.amount), "status": bid.status,
                "auction": auction_service.snapshot(a, bid.buyer)}

    return _commit(do, 201)


@api_bp.post("/auctions/<int:auction_id>/proxy")
@limiter.limit("30 per minute", key_func=rate_key)
@api_auth("write", roles=["buyer"])
def auction_proxy(auction_id):
    a = db.session.get(Auction, auction_id) or abort(404)
    b = _body()

    def do():
        p = auction_service.set_proxy(a, _buyer(), b.get("max_amount"), g.api_user)
        return {"proxy_id": p.id, "max_amount": float(p.max_amount), "active": p.active,
                "auction": auction_service.snapshot(a, p.buyer)}

    return _commit(do, 201)


# ------------------------------------------------------------------ orders & payments
@api_bp.get("/orders")
@limiter.limit(LIMIT, key_func=rate_key)
@api_auth("read")
def orders():
    q = sale_service.visible_orders_query(g.api_user)
    if request.args.get("status"):
        q = q.filter(SaleOrder.status == request.args["status"].upper())
    return ok(_page(q.order_by(SaleOrder.id.desc()), order_json))


@api_bp.get("/orders/<order_no>")
@limiter.limit(LIMIT, key_func=rate_key)
@api_auth("read")
def order_detail(order_no):
    o = sale_service.visible_orders_query(g.api_user).filter(SaleOrder.order_no == order_no).first()
    if o is None:
        abort(404)
    out = order_json(o)
    pay = o.payment
    out["payment"] = ({"txn_no": pay.txn_no, "status": pay.status, "escrow": pay.escrow_status, "method": pay.method,
                       "amount": float(pay.amount)} if pay else None)
    out["settlements"] = [{"no": s.settlement_no, "beneficiary": s.beneficiary_type, "net": float(s.net_amount),
                           "status": s.status, "paid_at": s.paid_at.isoformat() if s.paid_at else None}
                          for s in o.settlements]
    out["history"] = [{"from": h.from_status, "to": h.to_status, "at": h.created_at.isoformat(), "note": h.note}
                      for h in o.history]
    return ok(out)


@api_bp.post("/payments/webhook")
@limiter.limit("600 per minute")
def payment_webhook():
    """Gateway callback. Authenticated by HMAC signature (X-Gateway-Signature), not by API key."""
    payload = request.get_json(silent=True) or {}
    sig = request.headers.get("X-Gateway-Signature", "")
    try:
        pay = payment_service.handle_webhook(payload, sig)
        db.session.commit()
    except ValidationError as e:
        db.session.commit()  # persist the rejected event for forensics
        return jsonify({"error": "rejected", "message": e.message}), 400
    return ok({"txn_no": pay.txn_no, "status": pay.status, "escrow": pay.escrow_status})


# ------------------------------------------------------------------ shipments / tracking
def _visible_shipment(shipment_no):
    sh = shipment_service.visible_shipments_query(g.api_user).filter(Shipment.shipment_no == shipment_no).first()
    if sh is None:
        raise NotFound("Shipment not found")
    return sh


@api_bp.get("/shipments/<shipment_no>/track")
@limiter.limit("300 per minute", key_func=rate_key)
@api_auth("read")
def shipment_track(shipment_no):
    try:
        sh = _visible_shipment(shipment_no)
    except NotFound:
        abort(404)
    pts = sh.points.order_by(TrackingPoint.id).all()
    return ok({"shipment_no": sh.shipment_no, "status": sh.status, "seal_id": sh.seal.seal_id,
               "vehicle": sh.vehicle.reg_no, "origin": [sh.origin_lat, sh.origin_lng],
               "destination": [sh.dest_lat, sh.dest_lng], "route": sh.route_waypoints, "distance_km": sh.distance_km,
               "eta": sh.eta_at.isoformat() if sh.eta_at else None,
               "expected_delivery_at": sh.expected_delivery_at.isoformat() if sh.expected_delivery_at else None,
               "delayed": bool(sh.is_delayed), "deviations": sh.deviation_count or 0,
               "last": {"lat": sh.last_lat, "lng": sh.last_lng,
                        "at": sh.last_ping_at.isoformat() if sh.last_ping_at else None},
               "points": [{"lat": p.lat, "lng": p.lng, "at": p.recorded_at.isoformat(), "deviation_km": p.deviation_km,
                           "remaining_km": p.remaining_km, "source": p.source} for p in pts[-500:]]})


@api_bp.post("/shipments/<shipment_no>/points")
@limiter.limit("600 per minute", key_func=rate_key)
@api_auth("device")
def shipment_point(shipment_no):
    b = _body()

    def do():
        sh = _visible_shipment(shipment_no) if g.api_user.role not in ("admin", "apmc_officer") else \
            Shipment.query.filter_by(shipment_no=shipment_no).first()
        if sh is None:
            raise NotFound("Shipment not found")
        if b.get("lat") is None or b.get("lng") is None:
            raise ValidationError("lat and lng are required")
        at = None
        if b.get("recorded_at"):
            try:
                at = datetime.fromisoformat(str(b["recorded_at"]).replace("Z", ""))
            except ValueError as exc:
                raise ValidationError("recorded_at must be ISO-8601") from exc
        pt = shipment_service.add_point(sh, b["lat"], b["lng"], (b.get("source") or "DEVICE").upper()[:10],
                                        b.get("speed"), b.get("accuracy"), g.api_user, at)
        return {"point_id": pt.id, "deviation_km": pt.deviation_km, "remaining_km": pt.remaining_km,
                "shipment_status": sh.status, "eta": sh.eta_at.isoformat() if sh.eta_at else None,
                "delayed": bool(sh.is_delayed)}

    return _commit(do, 201)


# ------------------------------------------------------------------ devices
@api_bp.post("/devices/weighbridge")
@limiter.limit("120 per minute", key_func=rate_key)
@api_auth("device")
def device_weighbridge():
    """Weighbridge reading. Requires an API key (device scope) and an HMAC signature over
    device_payload(device_id, gross_kg, tare_kg, captured_at, vehicle) keyed with the API key."""
    from app.integrations.devices.base import device_payload, verify_reading

    if g.api_key is None:
        return jsonify({"error": "forbidden", "message": "Device endpoints require an API key"}), 403
    b = _body()
    for f in ("device_id", "gross_kg", "tare_kg", "captured_at", "signature"):
        if b.get(f) in (None, ""):
            return jsonify({"error": "invalid", "message": f"{f} is required"}), 422
    plaintext = request.headers["Authorization"][7:].strip()
    payload = device_payload(b["device_id"], b["gross_kg"], b["tare_kg"], b["captured_at"], b.get("vehicle") or "")
    if not verify_reading(plaintext, payload, b["signature"]):
        return jsonify({"error": "bad_signature", "message": "Reading signature verification failed"}), 401
    lot = ProduceLot.query.filter_by(lot_no=b.get("lot_no")).first() if b.get("lot_no") else None

    def do():
        t = quality_service.ingest_weighbridge(b["device_id"], b["gross_kg"], b["tare_kg"], b["captured_at"],
                                               b.get("vehicle"), lot, b["signature"])
        return {"ticket_no": t.ticket_no, "ticket_id": t.id, "net_kg": float(t.net_kg),
                "lot_no": lot.lot_no if lot else None}

    return _commit(do, 201)


# ------------------------------------------------------------------ ledger & reports
@api_bp.get("/ledger/verify")
@limiter.limit("20 per minute", key_func=rate_key)
@api_auth("read", perm="ledger.view")
def ledger_verify():
    res = ledger_service.verify_chain()
    return ok(res, 200)


@api_bp.get("/reports/<report_no>")
@limiter.limit(LIMIT, key_func=rate_key)
@api_auth("read", perm="report.view")
def report_detail(report_no):
    rec = report_service.visible_query(g.api_user).filter(ReportRecord.report_no == report_no).first()
    if rec is None:
        abort(404)
    import json

    from app.reports.exporters import to_json

    return ok(json.loads(to_json(rec)))


# ------------------------------------------------------------------ API keys (self-service for the caller)
@api_bp.post("/keys")
@limiter.limit("10 per hour", key_func=rate_key)
def create_key():
    """Session-authenticated users can mint keys for themselves (admin UI also uses apikey_service)."""
    err = resolve_principal()
    if err:
        return err
    if g.api_key is not None:
        return jsonify({"error": "forbidden", "message": "Use a browser session to create keys"}), 403
    b = _body()
    scopes = b.get("scopes") or ["read"]
    if "device" in scopes and g.api_user.role not in ("admin", "apmc_officer", "transporter", "driver", "inspector"):
        return jsonify({"error": "forbidden", "message": "Device scope not permitted for your role"}), 403

    def do():
        key, plaintext = apikey_service.generate(g.api_user, b.get("name") or "API key", scopes)
        return {"key": plaintext, "prefix": key.key_prefix, "scopes": apikey_service.scopes_of(key),
                "note": "Store this key now; it cannot be shown again."}

    return _commit(do, 201)


# ------------------------------------------------------------------ OpenAPI / docs
@api_bp.get("/openapi.json")
def openapi():
    from app.api.v1.openapi import spec

    return jsonify(spec(current_app.config["APP_VERSION"]))


DOCS_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>APMC e-Seal API</title><link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/swagger-ui/5.11.0/swagger-ui.min.css">
<style>body{margin:0;background:#fff}</style></head><body><div id="ui"></div>
<script src="https://cdnjs.cloudflare.com/ajax/libs/swagger-ui/5.11.0/swagger-ui-bundle.min.js"></script>
<script>window.onload=()=>SwaggerUIBundle({url:"{{ url }}",dom_id:"#ui",deepLinking:true,persistAuthorization:true});</script>
</body></html>"""


@api_bp.get("/docs")
def docs():
    from flask import url_for

    return render_template_string(DOCS_HTML, url=url_for("api.openapi"))

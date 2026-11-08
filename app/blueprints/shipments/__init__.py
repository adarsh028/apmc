"""Modules 13-16 (UI) - transport assignment, gate dispatch, GPS tracking, delivery & proof of delivery."""
import base64
import os
import re
import uuid

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required

from app.extensions import db
from app.models.apmc import Gate, MarketYard
from app.models.sale import SaleOrder
from app.models.shipment import Shipment, ShipmentEvent, ShipmentStatus, TrackingPoint
from app.services import lifecycle, shipment_service
from app.services.errors import ValidationError
from app.utils.helpers import paginate, parse_datetime, to_float, utcnow
from app.utils.permissions import Role, permission_required
from app.utils.web import get_or_404, json_run, run

bp = Blueprint("shipments", __name__, url_prefix="/shipments")


def _run(fn, success=None, redirect_to=None, error_redirect=None):
    """run() whose errors return to the same page (POST-only endpoints have no GET fallback)."""
    if error_redirect is None and isinstance(redirect_to, str):
        error_redirect = redirect_to
    return run(fn, success, redirect_to, error_redirect)
SS = ShipmentStatus


# ------------------------------------------------------------------ access helpers
def _party_id():
    p = current_user.party
    return p.id if p else None


def _is_transporter(sh):
    return current_user.role == Role.TRANSPORTER and _party_id() == sh.transporter_id


def _is_driver(sh):
    return current_user.role == Role.DRIVER and _party_id() == sh.driver_id


def _is_buyer(sh):
    return current_user.role == Role.BUYER and _party_id() == sh.order.buyer_id


def _is_farmer(sh):
    return current_user.role == Role.FARMER and _party_id() == sh.order.farmer_id


def _is_staff():
    return current_user.role in Role.STAFF


def _can_view(sh):
    if _is_staff():
        if current_user.role != Role.ADMIN and current_user.apmc_id and sh.order.apmc_id != current_user.apmc_id:
            return False
        return True
    return _is_transporter(sh) or _is_driver(sh) or _is_buyer(sh) or _is_farmer(sh)


def _load(shipment_id):
    sh = get_or_404(Shipment, shipment_id)
    if not _can_view(sh):
        abort(403)
    return sh


def _can_operate(sh):
    """Driver, owning transporter or staff with tracking/seal permission."""
    return _is_driver(sh) or _is_transporter(sh) or (_is_staff() and (current_user.can("tracking.update") or
                                                                     current_user.can("seal.scan")))


def _gates(apmc_id):
    return Gate.query.join(MarketYard).filter(MarketYard.apmc_id == apmc_id, Gate.active.is_(True)).all()


# ------------------------------------------------------------------ list
@bp.get("/")
@login_required
def index():
    q = shipment_service.visible_shipments_query(current_user)
    status = request.args.get("status")
    if status:
        q = q.filter(Shipment.status == status)
    if request.args.get("delayed"):
        q = q.filter(Shipment.is_delayed.is_(True))
    page = paginate(q, search_fields=[Shipment.shipment_no, Shipment.origin_label, Shipment.destination_label,
                                      Shipment.gate_pass_no],
                    sort_fields={"no": Shipment.shipment_no, "status": Shipment.status,
                                 "dispatch": Shipment.planned_dispatch_at, "created": Shipment.created_at},
                    default_sort=Shipment.id.desc())
    awaiting = []
    if current_user.can("shipment.assign") or current_user.role == Role.BUYER:
        oq = SaleOrder.query.filter(SaleOrder.status.in_(["PAYMENT_AUTHORIZED", "PAYMENT_PENDING"]))
        if current_user.role == Role.BUYER:
            oq = oq.filter(SaleOrder.buyer_id == (_party_id() or -1))
        elif current_user.role != Role.ADMIN and current_user.apmc_id:
            oq = oq.filter(SaleOrder.apmc_id == current_user.apmc_id)
        awaiting = [o for o in oq.order_by(SaleOrder.id).limit(30) if o.shipment is None]
    return render_template("shipments/index.html", page=page, statuses=SS.ALL, awaiting=awaiting)


# ------------------------------------------------------------------ assignment
@bp.route("/assign/<int:order_id>", methods=["GET", "POST"])
@login_required
def assign(order_id):
    order = get_or_404(SaleOrder, order_id)
    is_buyer = current_user.role == Role.BUYER and _party_id() == order.buyer_id
    if not (current_user.can("shipment.assign") or is_buyer):
        abort(403)
    if order.shipment:
        flash(f"Transport already assigned: {order.shipment.shipment_no}", "info")
        return redirect(url_for("shipments.detail", shipment_id=order.shipment.id))
    if request.method == "POST":
        waypoints = []
        for line in (request.form.get("waypoints") or "").splitlines():
            line = line.strip()
            if not line:
                continue
            m = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$", line)
            if not m:
                flash(f"Invalid waypoint '{line}' - use 'lat,lng' per line", "danger")
                return redirect(request.url)
            waypoints.append([float(m.group(1)), float(m.group(2))])
        sh, resp, _ = _run(lambda: shipment_service.assign(
            order, current_user, request.form.get("transporter_id", type=int), request.form.get("driver_id", type=int),
            request.form.get("vehicle_id", type=int), parse_datetime(request.form.get("planned_dispatch_at")),
            waypoints, request.form.get("gate_id", type=int)),
            lambda s: f"Shipment {s.shipment_no} created. Gate pass {s.gate_pass_no}.",
            lambda s: url_for("shipments.detail", shipment_id=s.id))
        return resp
    options = shipment_service.eligible_options(order)
    load_kg = shipment_service.load_kg(order)
    opts_json = [{"id": o["transporter"].id, "name": o["transporter"].name, "rating": o["transporter"].rating,
                  "on_time": o["transporter"].on_time_pct,
                  "drivers": [{"id": d.id, "label": f"{d.name} · DL valid to {d.dl_valid_to:%d-%m-%Y}"} for d in o["drivers"]],
                  "vehicles": [{"id": v.id, "label": f"{v.reg_no} · {v.vehicle_type} · {v.capacity_kg} kg"} for v in
                               o["vehicles"]]} for o in options]
    return render_template("shipments/assign.html", order=order, options=options, opts_json=opts_json,
                           load_kg=load_kg, gates=_gates(order.apmc_id),
                           default_dispatch=(utcnow().replace(second=0, microsecond=0)).strftime("%Y-%m-%dT%H:%M"))


# ------------------------------------------------------------------ detail & tracking
@bp.get("/<int:shipment_id>")
@login_required
def detail(shipment_id):
    sh = _load(shipment_id)
    checks = lifecycle.dispatch_checks(sh.seal, sh) if sh.status in (SS.CONFIRMED, SS.PICKUP_VERIFIED) else None
    events = ShipmentEvent.query.filter_by(shipment_id=sh.id).order_by(ShipmentEvent.id.desc()).all()
    roles = {"transporter": _is_transporter(sh), "driver": _is_driver(sh), "buyer": _is_buyer(sh),
             "farmer": _is_farmer(sh), "staff": _is_staff(), "operate": _can_operate(sh),
             "dispatch": current_user.can("dispatch.authorize"),
             "resolve": current_user.can("grievance.manage")}
    return render_template("shipments/detail.html", sh=sh, d=sh.delivery, checks=checks, events=events, roles=roles,
                           gates=_gates(sh.order.apmc_id), show_otp=current_app.debug or current_app.testing)


def _track_payload(sh):
    pts = sh.points.order_by(TrackingPoint.id).all()
    return {
        "shipment_no": sh.shipment_no, "status": sh.status, "is_delayed": sh.is_delayed,
        "route": sh.route_waypoints or [], "origin": [sh.origin_lat, sh.origin_lng], "destination": [sh.dest_lat, sh.dest_lng],
        "points": [{"lat": p.lat, "lng": p.lng, "t": p.recorded_at.isoformat() + "Z", "dev": p.deviation_km,
                    "rem": p.remaining_km, "src": p.source} for p in pts],
        "last": [sh.last_lat, sh.last_lng] if sh.last_lat is not None else None,
        "last_ping": sh.last_ping_at.isoformat() + "Z" if sh.last_ping_at else None,
        "eta": sh.eta_at.isoformat() + "Z" if sh.eta_at else None,
        "expected": sh.expected_delivery_at.isoformat() + "Z" if sh.expected_delivery_at else None,
        "deviations": sh.deviation_count or 0, "distance_km": sh.distance_km,
        "remaining_km": pts[-1].remaining_km if pts else sh.distance_km,
    }


@bp.get("/<int:shipment_id>/track.json")
@login_required
def track_json(shipment_id):
    return jsonify(_track_payload(_load(shipment_id)))


@bp.post("/<int:shipment_id>/point")
@login_required
def post_point(shipment_id):
    sh = _load(shipment_id)
    if not (_is_driver(sh) or _is_transporter(sh) or current_user.can("tracking.update")):
        abort(403)
    data = request.get_json(silent=True) or request.form

    def add():
        pt = shipment_service.add_point(sh, data.get("lat"), data.get("lng"), source=data.get("source") or "BROWSER",
                                        speed=to_float(data.get("speed")), accuracy=to_float(data.get("accuracy")),
                                        actor=current_user)
        return {"ok": True, "deviation_km": pt.deviation_km, "remaining_km": pt.remaining_km,
                "status": sh.status, "eta": sh.eta_at.isoformat() + "Z" if sh.eta_at else None}

    return json_run(add)


# ------------------------------------------------------------------ transporter actions
@bp.post("/<int:shipment_id>/confirm")
@login_required
def confirm(shipment_id):
    sh = _load(shipment_id)
    _, resp, _ = _run(lambda: shipment_service.confirm(sh, current_user), "Assignment confirmed.",
                     url_for("shipments.detail", shipment_id=sh.id))
    return resp


@bp.post("/<int:shipment_id>/decline")
@login_required
def decline(shipment_id):
    sh = _load(shipment_id)
    if not (_is_transporter(sh) or current_user.can("shipment.assign")):
        abort(403)
    _, resp, _ = _run(lambda: shipment_service.decline(sh, current_user, request.form.get("reason")),
                     "Assignment declined. The order can be re-assigned.", url_for("shipments.index"))
    return resp


@bp.post("/<int:shipment_id>/pickup")
@login_required
def pickup(shipment_id):
    sh = _load(shipment_id)
    if not _can_operate(sh):
        abort(403)
    scan, resp, err = _run(lambda: shipment_service.pickup_scan(
        sh, current_user, request.form.get("code"), to_float(request.form.get("lat")), to_float(request.form.get("lng")),
        request.form.get("method") or "QR", request.form.get("hash") or None),
        redirect_to=url_for("shipments.detail", shipment_id=sh.id))
    if scan is not None:
        flash(f"Pickup seal scan: {scan.result} - {scan.detail}", "success" if scan.result == "VALID" else "danger")
    return resp


@bp.post("/<int:shipment_id>/checkpoint")
@login_required
def checkpoint(shipment_id):
    sh = _load(shipment_id)
    if not _can_operate(sh):
        abort(403)
    scan, resp, _ = _run(lambda: shipment_service.checkpoint(
        sh, current_user, request.form.get("code"), request.form.get("label") or "Checkpoint",
        to_float(request.form.get("lat")), to_float(request.form.get("lng")), request.form.get("method") or "QR"),
        redirect_to=url_for("shipments.detail", shipment_id=sh.id))
    if scan is not None:
        flash(f"Checkpoint seal revalidation: {scan.result} - {scan.detail}",
              "success" if scan.result == "VALID" else "danger")
    return resp


@bp.post("/<int:shipment_id>/driver-status")
@login_required
def driver_status(shipment_id):
    sh = _load(shipment_id)
    if not _can_operate(sh):
        abort(403)
    _, resp, _ = _run(lambda: shipment_service.driver_status(sh, current_user, request.form.get("status"),
                                                            request.form.get("note")),
                     "Status updated.", url_for("shipments.detail", shipment_id=sh.id))
    return resp


@bp.post("/<int:shipment_id>/simulate")
@login_required
@permission_required("tracking.update", "dispatch.authorize")
def simulate(shipment_id):
    from app.integrations.gps.simulator import simulate_trip

    sh = _load(shipment_id)
    steps = max(3, min(40, request.form.get("steps", 10, type=int)))
    deviate = request.form.get("deviate")

    def go():
        if sh.status not in (SS.DISPATCHED, SS.IN_TRANSIT):
            raise ValidationError("Only dispatched shipments can be simulated")
        pts = list(simulate_trip(sh.route_waypoints, steps, deviate_at=steps // 2 if deviate else None))
        stop = len(pts) - 1 if request.form.get("full") else max(2, len(pts) - 2)
        n = 0
        for i, (lat, lng) in enumerate(pts[1:stop + 1], start=1):
            shipment_service.add_point(sh, lat, lng, "SIMULATOR", speed=40.0, actor=current_user)
            n = i
        return n

    n, resp, _ = _run(go, redirect_to=url_for("shipments.detail", shipment_id=sh.id))
    if n is not None:
        flash(f"Trip simulator posted {n} GPS point(s){' with an injected deviation' if deviate else ''}.", "success")
    return resp


# ------------------------------------------------------------------ gate
@bp.get("/gate")
@login_required
@permission_required("dispatch.authorize")
def gate():
    q = Shipment.query.join(SaleOrder).filter(Shipment.status.in_([SS.ASSIGNED, SS.CONFIRMED, SS.PICKUP_VERIFIED]))
    if current_user.role != Role.ADMIN and current_user.apmc_id:
        q = q.filter(SaleOrder.apmc_id == current_user.apmc_id)
    rows = []
    for sh in q.order_by(Shipment.planned_dispatch_at).all():
        checks = lifecycle.dispatch_checks(sh.seal, sh)
        rows.append({"sh": sh, "checks": checks, "ok": all(c[1] for c in checks)})
    recent = Shipment.query.join(SaleOrder).filter(Shipment.dispatched_at.isnot(None))
    if current_user.role != Role.ADMIN and current_user.apmc_id:
        recent = recent.filter(SaleOrder.apmc_id == current_user.apmc_id)
    recent = recent.order_by(Shipment.dispatched_at.desc()).limit(10).all()
    apmc_id = current_user.apmc_id or (rows[0]["sh"].order.apmc_id if rows else None)
    return render_template("shipments/gate.html", rows=rows, recent=recent, gates=_gates(apmc_id) if apmc_id else [])


@bp.post("/<int:shipment_id>/authorize")
@login_required
@permission_required("dispatch.authorize")
def authorize(shipment_id):
    sh = _load(shipment_id)
    back = request.form.get("next") or url_for("shipments.gate")
    _, resp, _ = _run(lambda: shipment_service.authorize_dispatch(
        sh, current_user, request.form.get("gate_pass_no"), to_float(request.form.get("lat")),
        to_float(request.form.get("lng")), request.form.get("gate_id", type=int)),
        f"Dispatch authorized for {sh.shipment_no}. Seal moved to DISPATCHED.", back, error_redirect=back)
    return resp


# ------------------------------------------------------------------ delivery
@bp.post("/<int:shipment_id>/delivery/scan")
@login_required
def delivery_scan(shipment_id):
    sh = _load(shipment_id)
    if not (_is_buyer(sh) or current_user.can("delivery.confirm") and _is_staff()):
        abort(403)
    res, resp, _ = _run(lambda: shipment_service.start_delivery(
        sh, current_user, request.form.get("code"), to_float(request.form.get("lat")), to_float(request.form.get("lng")),
        request.form.get("method") or "QR", request.form.get("hash") or None),
        redirect_to=url_for("shipments.detail", shipment_id=sh.id) + "#delivery")
    if res is not None:
        d, scan, otp = res
        if scan.result != "VALID":
            flash(f"Destination seal scan failed: {scan.result} - {scan.detail}. Do not accept the consignment.", "danger")
        else:
            msg = "Seal verified. A delivery OTP has been sent to the buyer's registered mobile."
            if otp and (current_app.debug or current_app.testing):
                msg += f" [Simulated SMS] OTP: {otp}"
            flash(msg, "success")
    return resp


def _save_signature(data_url, pod_no):
    if not data_url or not data_url.startswith("data:image/png;base64,"):
        return None
    raw = base64.b64decode(data_url.split(",", 1)[1])
    if len(raw) > 2 * 1024 * 1024:
        raise ValidationError("Signature image too large")
    folder = os.path.join(current_app.config["UPLOAD_FOLDER"], "signatures")
    os.makedirs(folder, exist_ok=True)
    fname = f"{pod_no}_{uuid.uuid4().hex[:8]}.png"
    with open(os.path.join(folder, fname), "wb") as fh:
        fh.write(raw)
    return f"signatures/{fname}"


def _save_photo(file, d):
    """Store delivery photo as a Document (versioned, checksummed)."""
    from app.models.admin import Document
    from app.utils.crypto import sha256_hex
    from app.utils.helpers import allowed_file
    from app.utils.ids import next_id

    if not file or not file.filename:
        return None
    if not allowed_file(file.filename) or file.filename.rsplit(".", 1)[1].lower() not in ("png", "jpg", "jpeg", "webp"):
        raise ValidationError("Delivery photo must be PNG/JPG/WEBP")
    data = file.read()
    folder = os.path.join(current_app.config["UPLOAD_FOLDER"], "delivery")
    os.makedirs(folder, exist_ok=True)
    ext = file.filename.rsplit(".", 1)[1].lower()
    fname = f"{d.pod_no}_{uuid.uuid4().hex[:8]}.{ext}"
    with open(os.path.join(folder, fname), "wb") as fh:
        fh.write(data)
    doc = Document(doc_no=next_id("document", utcnow().strftime("%Y")), owner_type="delivery", owner_id=d.id,
                   category="DELIVERY_PHOTO", title=f"Delivery photo {d.pod_no}", original_filename=file.filename[:255],
                   storage_ref=f"delivery/{fname}", mime_type=file.mimetype, size_bytes=len(data), sha256=sha256_hex(data),
                   uploaded_by_id=current_user.id, visibility="APMC", verification_status="VERIFIED")
    db.session.add(doc)
    db.session.flush()
    return doc.id


@bp.post("/<int:shipment_id>/delivery/complete")
@login_required
def delivery_complete(shipment_id):
    sh = _load(shipment_id)
    if not (_is_buyer(sh) or current_user.can("delivery.confirm") and _is_staff()):
        abort(403)
    f = request.form
    d = sh.delivery
    if d is None:
        flash("Scan the seal at destination first.", "danger")
        return redirect(url_for("shipments.detail", shipment_id=sh.id))

    def complete():
        sig = _save_signature(f.get("signature_data"), d.pod_no)
        photo = _save_photo(request.files.get("photo"), d)
        quality_ok = f.get("quality_ok") == "1"
        remarks = f.get("quality_remarks")
        if f.get("issue_type"):
            quality_ok = False
            remarks = f"{f.get('issue_type')}: {remarks or ''}".strip()
        return shipment_service.complete_delivery(
            sh, current_user, f.get("otp"), f.get("receiver_name"), f.get("delivered_qty"), quality_ok, remarks,
            receiver_mobile=f.get("receiver_mobile"), signature_path=sig, photo_document_id=photo,
            lat=to_float(f.get("lat")), lng=to_float(f.get("lng")))

    res, resp, _ = _run(complete, redirect_to=url_for("shipments.detail", shipment_id=sh.id) + "#delivery")
    if res is not None:
        if res.status == "DISCREPANCY":
            flash(f"Delivery recorded with discrepancy ({res.discrepancy_type}). Settlement is on hold and a grievance "
                  "has been opened.", "warning")
        else:
            flash(f"Delivery confirmed - POD {res.pod_no}. Escrow released and settlements processed.", "success")
    return resp


@bp.post("/<int:shipment_id>/delivery/resolve")
@login_required
@permission_required("grievance.manage")
def resolve(shipment_id):
    sh = _load(shipment_id)
    d = sh.delivery
    if d is None:
        abort(404)
    qty = request.form.get("accepted_qty")
    back = request.form.get("next") or url_for("shipments.detail", shipment_id=sh.id)
    _, resp, _ = _run(lambda: shipment_service.resolve_discrepancy(d, current_user, qty or None,
                                                                  request.form.get("note")),
                     "Discrepancy resolved and settlement released.", back)
    return resp


# ------------------------------------------------------------------ PDFs
def _pdf_response(data, filename):
    import io

    return send_file(io.BytesIO(data), mimetype="application/pdf", as_attachment=False, download_name=filename)


@bp.get("/<int:shipment_id>/gate-pass.pdf")
@login_required
def gate_pass_pdf(shipment_id):
    from app.reports.pdf import PdfMeta, build_pdf
    from app.utils.crypto import hash_obj

    sh = _load(shipment_id)
    o = sh.order
    base = current_app.config["PLATFORM_BASE_URL"].rstrip("/")
    payload = {"gate_pass": sh.gate_pass_no, "shipment": sh.shipment_no, "token": sh.gate_pass_token,
               "seal": sh.seal.seal_id, "vehicle": sh.vehicle.reg_no}
    meta = PdfMeta(title="Gate Pass / Transport Assignment", report_no=sh.gate_pass_no or "-",
                   organization=o.apmc.name, apmc_code=o.apmc.code, market_yard=sh.gate.name if sh.gate else "-",
                   period=f"Valid until {sh.gate_pass_valid_until:%d-%m-%Y %H:%M}" if sh.gate_pass_valid_until else "-",
                   generated_at=utcnow().strftime("%d-%m-%Y %H:%M UTC"), generated_by=current_user.full_name,
                   status=sh.status, checksum=hash_obj(payload)[:32],
                   verify_url=f"{base}/verify/{sh.seal.seal_id}", signature_ref=sh.gate_pass_token[:16] + "…")
    blocks = [
        ("heading", "Consignment"),
        ("kv", [("Shipment No.", sh.shipment_no), ("Sale Order", o.order_no), ("Produce Lot", sh.lot.lot_no),
                ("Seal ID", sh.seal.seal_id), ("Commodity", f"{sh.lot.commodity.name} {sh.lot.grade.code if sh.lot.grade else ''}"),
                ("Quantity", f"{o.quantity} {o.unit} ({sh.load_kg} kg)"), ("Buyer", o.buyer.business_name),
                ("Farmer", o.farmer.farmer_code)]),
        ("heading", "Transport"),
        ("kv", [("Transporter", sh.transporter.name), ("Driver", sh.driver.name),
                ("Driving Licence", f"{sh.driver.dl_number} (valid to {sh.driver.dl_valid_to:%d-%m-%Y})"),
                ("Vehicle", f"{sh.vehicle.reg_no} - {sh.vehicle.vehicle_type} {sh.vehicle.capacity_kg} kg"),
                ("Origin", sh.origin_label), ("Destination", sh.destination_label),
                ("Distance", f"{sh.distance_km} km"), ("Planned dispatch", f"{sh.planned_dispatch_at:%d-%m-%Y %H:%M}" if sh.planned_dispatch_at else "-")]),
        ("heading", "Gate verification token (scan at gate)"),
        ("qr", {"data": f"GATEPASS|{sh.gate_pass_no}|{sh.gate_pass_token}", "size_mm": 32}),
        ("small", "Dispatch is permitted only after APMC verification of seal, payment authorization, driver and vehicle documents."),
        ("signature", {"by": "APMC Dispatch Officer", "ref": sh.gate_pass_no, "designation": "Gate Officer",
                       "date": utcnow().strftime("%d-%m-%Y")}),
    ]
    return _pdf_response(build_pdf(meta, blocks), f"GATEPASS_{sh.gate_pass_no}.pdf")


@bp.get("/<int:shipment_id>/pod.pdf")
@login_required
def pod_pdf(shipment_id):
    from app.reports.pdf import PdfMeta, build_pdf

    sh = _load(shipment_id)
    d = sh.delivery
    if d is None or not d.otp_verified:
        abort(404)
    o = sh.order
    base = current_app.config["PLATFORM_BASE_URL"].rstrip("/")
    meta = PdfMeta(title="Electronic Proof of Delivery (DLR)", report_no=d.pod_no, organization=o.apmc.name,
                   apmc_code=o.apmc.code, period=f"{d.delivered_at:%d-%m-%Y %H:%M}" if d.delivered_at else "-",
                   generated_at=utcnow().strftime("%d-%m-%Y %H:%M UTC"), generated_by=current_user.full_name,
                   status=d.status, checksum=d.pod_hash or "-", verify_url=f"{base}/verify/{sh.seal.seal_id}",
                   signature_ref=(d.pod_hash or "")[:24])
    blocks = [
        ("kv", [("Delivery Report No.", d.pod_no), ("Shipment No.", sh.shipment_no), ("Produce Lot ID", sh.lot.lot_no),
                ("Seal ID", sh.seal.seal_id), ("Buyer", o.buyer.business_name), ("Receiver", d.receiver_name),
                ("Delivery location", sh.destination_label),
                ("Delivery date & time", f"{d.delivered_at:%d-%m-%Y %H:%M}" if d.delivered_at else "-"),
                ("Sealed quantity", f"{o.quantity} {o.unit}"), ("Delivered quantity", f"{d.delivered_qty} {o.unit}"),
                ("Seal validation", "VALID" if d.seal_scan_ok else "FAILED"),
                ("Quality confirmation", "OK" if d.quality_ok else f"NOT OK - {d.quality_remarks or ''}"),
                ("OTP verification", "Verified" if d.otp_verified else "Pending"),
                ("Signature reference", d.signature_path or "-"),
                ("Photograph reference", f"Document #{d.photo_document_id}" if d.photo_document_id else "-"),
                ("Delivery status", d.status), ("Discrepancy", f"{d.discrepancy_type}: {d.discrepancy_details}" if d.discrepancy_type else "None"),
                ("Location (lat, lng)", f"{d.lat}, {d.lng}" if d.lat is not None else "-")]),
    ]
    if d.signature_path:
        path = os.path.join(current_app.config["UPLOAD_FOLDER"], d.signature_path)
        if os.path.exists(path):
            blocks += [("heading", "Receiver signature"), ("image", {"path": path, "width": 160, "height": 60})]
    blocks.append(("paragraph", "Certified that the above sealed consignment was delivered to the authorised purchaser "
                                "after destination seal verification and OTP confirmation."))
    return _pdf_response(build_pdf(meta, blocks), f"DLR_{d.pod_no}.pdf")

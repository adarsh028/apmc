"""Modules 13-16 - Transport assignment, dispatch & gate verification, GPS tracking, delivery & POD."""
import secrets
from datetime import timedelta

from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.models.sale import SaleStatus
from app.models.seal import SealStatus
from app.models.shipment import Delivery, Shipment, ShipmentEvent, ShipmentStatus, TrackingPoint
from app.models.transport import Driver, Transporter, Vehicle
from app.services import (
    audit_service,
    fraud_service,
    ledger_service,
    lifecycle,
    notification_service,
    seal_service,
    settings_service,
)
from app.services.errors import LifecycleError, PermissionDenied, ValidationError
from app.utils.crypto import hash_obj, random_otp
from app.utils.geo import distance_from_route_km, haversine_km, route_length_km
from app.utils.helpers import utcnow
from app.utils.ids import next_id

SS = ShipmentStatus
KG_PER_UNIT = {"QTL": 100, "KG": 1, "MT": 1000}


def _event(sh, etype, desc, actor=None, lat=None, lng=None, label=None, validation=None):
    db.session.add(ShipmentEvent(shipment_id=sh.id, event_type=etype, description=(desc or "")[:255], lat=lat, lng=lng,
                                 location_label=label, validation=validation, actor_id=getattr(actor, "id", None),
                                 created_at=utcnow()))


def load_kg(order):
    return float(order.quantity) * KG_PER_UNIT.get(order.unit, 100)


def validate_assignment(order, transporter, driver, vehicle):
    """Doc 13: licence/document validation and capacity validation. Returns list of problems."""
    problems = []
    if transporter.status != "APPROVED":
        problems.append("Transporter is not approved by APMC")
    if driver.transporter_id != transporter.id:
        problems.append("Driver does not belong to the transporter")
    if vehicle.transporter_id != transporter.id:
        problems.append("Vehicle does not belong to the transporter")
    if driver.status != "APPROVED":
        problems.append("Driver is not approved")
    if not driver.documents_valid():
        problems.append(f"Driving licence expired on {driver.dl_valid_to}")
    if vehicle.status != "APPROVED":
        problems.append("Vehicle is not approved")
    issues = vehicle.document_issues()
    if issues:
        problems.append("Vehicle documents: " + ", ".join(issues))
    kg = load_kg(order)
    if vehicle.capacity_kg < kg:
        problems.append(f"Vehicle capacity {vehicle.capacity_kg} kg is less than load {kg:.0f} kg")
    busy_v = Shipment.query.filter(Shipment.vehicle_id == vehicle.id, Shipment.status.in_(SS.ACTIVE)).first()
    if busy_v:
        problems.append(f"Vehicle is already assigned to shipment {busy_v.shipment_no}")
    busy_d = Shipment.query.filter(Shipment.driver_id == driver.id, Shipment.status.in_(SS.ACTIVE)).first()
    if busy_d:
        problems.append(f"Driver is already assigned to shipment {busy_d.shipment_no}")
    return problems


def eligible_options(order):
    """Approved transporters with at least one valid driver+vehicle combination."""
    out = []
    kg = load_kg(order)
    for t in Transporter.query.filter_by(apmc_id=order.apmc_id, status="APPROVED"):
        drivers = [d for d in t.drivers.filter_by(status="APPROVED") if d.documents_valid() and
                   not Shipment.query.filter(Shipment.driver_id == d.id, Shipment.status.in_(SS.ACTIVE)).first()]
        vehicles = [v for v in t.vehicles.filter_by(status="APPROVED") if v.documents_valid() and v.capacity_kg >= kg
                    and not Shipment.query.filter(Shipment.vehicle_id == v.id, Shipment.status.in_(SS.ACTIVE)).first()]
        if drivers and vehicles:
            out.append({"transporter": t, "drivers": drivers, "vehicles": vehicles})
    return out


def assign(order, actor, transporter_id, driver_id, vehicle_id, planned_dispatch_at=None, waypoints=None, gate_id=None):
    if not (actor.can("shipment.assign") or (actor.role == "buyer" and actor.party and actor.party.id == order.buyer_id)):
        raise PermissionDenied("Not authorised to assign transport")
    if order.status not in (SaleStatus.PAYMENT_PENDING, SaleStatus.PAYMENT_AUTHORIZED):
        raise ValidationError(f"Transport cannot be assigned for an order in status {order.status}")
    if order.shipment:
        raise ValidationError(f"Order already has shipment {order.shipment.shipment_no}")
    t, d, v = db.session.get(Transporter, transporter_id), db.session.get(Driver, driver_id), db.session.get(Vehicle, vehicle_id)
    if not (t and d and v):
        raise ValidationError("Select transporter, driver and vehicle")
    problems = validate_assignment(order, t, d, v)
    if problems:
        for p in problems:
            if "expired" in p or "documents" in p.lower():
                fraud_service.on_expired_documents("vehicle" if "Vehicle" in p else "driver",
                                                   v.id if "Vehicle" in p else d.id,
                                                   v.reg_no if "Vehicle" in p else d.code, [p], order.apmc_id)
        raise ValidationError("Assignment rejected: " + "; ".join(problems), details={"problems": problems})
    lot = order.lot
    origin = (lot.source_lat, lot.source_lng)
    dest = (order.delivery_lat, order.delivery_lng) if order.delivery_lat is not None else origin
    route = [list(origin)] + [list(map(float, w)) for w in (waypoints or [])] + [list(dest)]
    dist = round(route_length_km(route) * 1.15, 1) if route_length_km(route) else 0.0
    speed = 40.0
    planned = planned_dispatch_at or utcnow() + timedelta(hours=2)
    sh = Shipment(shipment_no=next_id("shipment", order.apmc.code + "-" + utcnow().strftime("%y")), order_id=order.id,
                  lot_id=lot.id, seal_id=order.seal_id, transporter_id=t.id, driver_id=d.id, vehicle_id=v.id,
                  load_kg=load_kg(order), origin_label=lot.source_address or f"{lot.farmer.village}",
                  origin_lat=origin[0], origin_lng=origin[1], destination_label=order.delivery_address,
                  dest_lat=dest[0], dest_lng=dest[1], route_waypoints=route, distance_km=dist,
                  planned_dispatch_at=planned, expected_delivery_at=planned + timedelta(hours=dist / speed + 1),
                  transport_charge=order.transport_charges, gate_id=gate_id, assigned_by_id=actor.id,
                  status=SS.ASSIGNED)
    sh.gate_pass_no = next_id("gatepass", order.apmc.code)
    sh.gate_pass_token = secrets.token_hex(16)
    sh.gate_pass_valid_until = planned + timedelta(hours=24)
    db.session.add(sh)
    db.session.flush()
    v.available = False
    d.available = False
    _event(sh, "ASSIGNED", f"Assigned {t.name}, vehicle {v.reg_no}, driver {d.name}", actor)
    audit_service.log("shipment_assigned", "RECORD", sh)
    ctx = {"shipment_no": sh.shipment_no, "vehicle": v.reg_no, "driver": d.name, "when": f"{planned:%d-%m-%Y %H:%M}"}
    notification_service.notify([u for u in (t.user, d.user, order.buyer.user, order.farmer.user) if u],
                                "shipment.assigned", ctx, link=f"/shipments/{sh.id}")
    return sh


def confirm(sh, actor):
    if actor.role == "transporter" and (not actor.party or actor.party.id != sh.transporter_id):
        raise PermissionDenied("Not your assignment")
    if not actor.can("shipment.confirm") and not actor.can("shipment.assign"):
        raise PermissionDenied("Not authorised")
    if sh.status != SS.ASSIGNED:
        raise ValidationError("Assignment already confirmed")
    sh.status, sh.confirmed_at = SS.CONFIRMED, utcnow()
    _event(sh, "CONFIRMED", "Transporter confirmed assignment", actor)
    audit_service.log("shipment_confirmed", "APPROVAL", sh)
    return sh


def decline(sh, actor, reason):
    if sh.status not in (SS.ASSIGNED, SS.CONFIRMED):
        raise ValidationError("Cannot decline at this stage")
    sh.status, sh.cancel_reason = SS.CANCELLED, reason or "Declined by transporter"
    sh.vehicle.available = sh.driver.available = True
    _event(sh, "CANCELLED", sh.cancel_reason, actor)
    audit_service.log("shipment_declined", "RECORD", sh, remarks=reason)
    return sh


def pickup_scan(sh, actor, code, lat=None, lng=None, method="QR", presented_hash=None):
    """Seal scan at the source / gate before loading."""
    if sh.status not in (SS.CONFIRMED, SS.PICKUP_VERIFIED):
        raise ValidationError("Assignment must be confirmed before pickup")
    seal, scan = seal_service.scan(code, "PICKUP", actor, method, lat, lng, sh.origin_label, presented_hash,
                                   shipment=sh)
    _event(sh, "PICKUP_SCAN", scan.detail, actor, lat, lng, sh.origin_label, scan.result)
    if scan.result != "VALID":
        from app.integrations.anomaly.rules import Score

        if seal is not None:
            fraud_service.raise_alert("SEAL_MISMATCH", "shipment", sh.id, sh.shipment_no,
                                      Score(75, True, [f"pickup scan: {scan.detail}"]), apmc_id=sh.order.apmc_id)
        return scan
    sh.status, sh.pickup_verified_at = SS.PICKUP_VERIFIED, utcnow()
    return scan


def gate_checklist(sh):
    return lifecycle.dispatch_checks(sh.seal, sh)


def authorize_dispatch(sh, officer, gate_pass_no=None, lat=None, lng=None, gate_id=None):
    """Doc 14: all checks must pass; otherwise mismatch alert and dispatch blocked."""
    from app.services import sale_service

    if not officer.can("dispatch.authorize"):
        raise PermissionDenied("Not authorised to authorize dispatch")
    if sh.status != SS.PICKUP_VERIFIED:
        raise ValidationError("Seal pickup scan must be verified before dispatch")
    if gate_pass_no is not None and gate_pass_no.strip() != sh.gate_pass_no:
        _event(sh, "GATE_OUT", "Gate pass mismatch", officer, lat, lng, validation="MISMATCH")
        audit_service.log("dispatch_blocked", "SECURITY", sh, result="DENIED", remarks="gate pass mismatch")
        raise ValidationError("Gate pass number does not match this shipment")
    try:
        lifecycle.transition(sh.seal, SealStatus.DISPATCHED, officer, note=f"Gate-out {sh.shipment_no}",
                             lat=lat, lng=lng, location_label=sh.gate.name if sh.gate else sh.origin_label,
                             context={"shipment": sh, "order": sh.order}, system=True)
    except LifecycleError as e:
        from app.integrations.anomaly.rules import Score

        _event(sh, "GATE_OUT", "Dispatch blocked: " + "; ".join(e.failed_guards), officer, lat, lng,
               validation="BLOCKED")
        fraud_service.raise_alert("SEAL_MISMATCH", "shipment", sh.id, sh.shipment_no,
                                  Score(55, True, ["unauthorized dispatch attempt: " + "; ".join(e.failed_guards)]),
                                  apmc_id=sh.order.apmc_id, notify=False)
        raise
    now = utcnow()
    sh.status, sh.dispatched_at, sh.dispatch_authorized_by_id = SS.DISPATCHED, now, officer.id
    sh.dispatch_lat, sh.dispatch_lng = lat, lng
    if gate_id:
        sh.gate_id = gate_id
    sh.eta_at = now + timedelta(hours=(sh.distance_km or 0) / 40.0 + 0.5)
    sh.driver.current_status = "ON_TRIP"
    _event(sh, "GATE_OUT", "Dispatch authorized", officer, lat, lng, validation="OK")
    sale_service.set_status(sh.order, SaleStatus.IN_TRANSIT, officer, f"Dispatched {sh.shipment_no}")
    ledger_service.anchor("DISPATCH", "shipment", sh.shipment_no,
                          {"shipment": sh.shipment_no, "seal": sh.seal.seal_id, "vehicle": sh.vehicle.reg_no,
                           "ts": now.isoformat()})
    audit_service.log("dispatch_authorized", "APPROVAL", sh)
    notification_service.notify([u for u in (sh.order.buyer.user, sh.order.farmer.user) if u], "shipment.dispatched", {
        "shipment_no": sh.shipment_no, "seal_id": sh.seal.seal_id, "eta": f"{sh.eta_at:%d-%m-%Y %H:%M}"},
        link=f"/shipments/{sh.id}")
    return sh


def add_point(sh, lat, lng, source="DEVICE", speed=None, accuracy=None, actor=None, recorded_at=None):
    """Doc 15: GPS point -> corridor deviation, remaining distance, ETA, delay detection."""
    if sh.status not in (SS.DISPATCHED, SS.IN_TRANSIT):
        raise ValidationError("Tracking is only accepted for dispatched shipments")
    lat, lng = float(lat), float(lng)
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValidationError("Invalid coordinates")
    route = [tuple(p) for p in (sh.route_waypoints or [])]
    dev = round(distance_from_route_km((lat, lng), route), 2) if route else 0.0
    remaining = round(haversine_km(lat, lng, sh.dest_lat, sh.dest_lng) * 1.15, 2)
    now = recorded_at or utcnow()
    pt = TrackingPoint(shipment_id=sh.id, lat=lat, lng=lng, speed_kmph=speed, accuracy_m=accuracy, source=source,
                       deviation_km=dev, remaining_km=remaining, recorded_at=now)
    db.session.add(pt)
    sh.last_lat, sh.last_lng, sh.last_ping_at = lat, lng, now
    if sh.status == SS.DISPATCHED:
        sh.status = SS.IN_TRANSIT
        lifecycle.transition(sh.seal, SealStatus.IN_TRANSIT, actor, note="First GPS fix after dispatch", lat=lat, lng=lng,
                             context={"shipment": sh}, system=True)
    sh.eta_at = now + timedelta(hours=remaining / max(speed or 40.0, 10.0))
    threshold = float(settings_service.get("logistics.route_deviation_km"))
    if dev > threshold:
        recent = sh.points.order_by(TrackingPoint.id.desc()).limit(5).all()
        consecutive = 1 + sum(1 for p in recent if (p.deviation_km or 0) > threshold)
        sh.deviation_count = (sh.deviation_count or 0) + 1
        _event(sh, "DEVIATION", f"{dev} km off planned route", actor, lat, lng, validation="ALERT")
        db.session.flush()
        alert = fraud_service.on_tracking_point(sh, pt, consecutive)
        if alert and alert.evidence.get("occurrences", 1) == 1:
            notification_service.notify([u for u in (sh.order.buyer.user, sh.transporter.user) if u],
                                        "shipment.deviation", {"shipment_no": sh.shipment_no, "km": dev})
    check_delay(sh)
    db.session.flush()
    return pt


def checkpoint(sh, actor, code, label, lat=None, lng=None, method="QR"):
    """Seal revalidation at a checkpoint (doc 15)."""
    if sh.status not in (SS.DISPATCHED, SS.IN_TRANSIT):
        raise ValidationError("Shipment not in transit")
    seal, scan = seal_service.scan(code, "CHECKPOINT", actor, method, lat, lng, label, shipment=sh)
    _event(sh, "CHECKPOINT", f"{label}: {scan.detail}", actor, lat, lng, label, scan.result)
    if lat is not None:
        add_point(sh, lat, lng, "MANUAL", actor=actor)
    return scan


def driver_status(sh, actor, status, note=None):
    allowed = ["ON_TRIP", "BREAK", "BREAKDOWN", "LOADING", "UNLOADING", "AT_CHECKPOINT"]
    if status not in allowed:
        raise ValidationError("Invalid status")
    sh.driver.current_status = status if status in ("ON_TRIP", "BREAK") else sh.driver.current_status
    _event(sh, "STATUS", f"Driver: {status}. {note or ''}", actor, sh.last_lat, sh.last_lng)
    return sh


def check_delay(sh):
    grace = int(settings_service.get("logistics.delay_grace_minutes"))
    if sh.status in (SS.DISPATCHED, SS.IN_TRANSIT) and sh.expected_delivery_at:
        late = (sh.eta_at or utcnow()) > sh.expected_delivery_at + timedelta(minutes=grace)
        if late and not sh.is_delayed:
            sh.is_delayed = True
            _event(sh, "DELAY", f"Expected by {sh.expected_delivery_at:%d-%m %H:%M}, ETA {sh.eta_at:%d-%m %H:%M}")
            notification_service.notify([u for u in (sh.order.buyer.user,) if u], "shipment.delayed", {
                "shipment_no": sh.shipment_no, "expected": f"{sh.expected_delivery_at:%d-%m-%Y %H:%M}"})
    return sh.is_delayed


def check_all_delays():
    n = 0
    for sh in Shipment.query.filter(Shipment.status.in_([SS.DISPATCHED, SS.IN_TRANSIT])).all():
        if sh.last_ping_at is None or sh.last_ping_at < utcnow() - timedelta(minutes=30):
            sh.eta_at = max(sh.eta_at or utcnow(), utcnow())
        if check_delay(sh):
            n += 1
    return n


# ======================================================================= delivery
def start_delivery(sh, actor, code, lat=None, lng=None, method="QR", presented_hash=None):
    """Destination seal scan; generates and sends delivery OTP to buyer."""
    if sh.status not in (SS.DISPATCHED, SS.IN_TRANSIT):
        raise ValidationError("Shipment is not in transit")
    seal, scan = seal_service.scan(code, "DELIVERY", actor, method, lat, lng, sh.destination_label, presented_hash,
                                   shipment=sh)
    _event(sh, "DELIVERY_SCAN", scan.detail, actor, lat, lng, sh.destination_label, scan.result)
    d = sh.delivery
    if d is None:
        d = Delivery(pod_no=next_id("pod", sh.order.apmc.code), shipment_id=sh.id, order_id=sh.order_id)
        db.session.add(d)
    d.seal_scan_ok = scan.result == "VALID"
    d.lat, d.lng = lat, lng
    if not d.seal_scan_ok:
        db.session.flush()
        return d, scan, None
    otp = random_otp()
    d.otp_hash = generate_password_hash(otp)
    d.otp_expires_at = utcnow() + timedelta(minutes=int(settings_service.get("logistics.delivery_otp_minutes")))
    d.otp_attempts = 0
    db.session.flush()
    buyer = sh.order.buyer
    if buyer.user:
        notification_service.notify(buyer.user, "delivery.otp", {"shipment_no": sh.shipment_no, "otp": otp},
                                    force=True)
    elif buyer.mobile:
        notification_service.send_sms_direct(buyer.mobile, "delivery.otp", {"shipment_no": sh.shipment_no, "otp": otp})
    return d, scan, otp


def complete_delivery(sh, actor, otp, receiver_name, delivered_qty, quality_ok, quality_remarks=None,
                      receiver_mobile=None, signature_path=None, photo_document_id=None, lat=None, lng=None):
    from app.services import grievance_service, payment_service, sale_service

    d = sh.delivery
    if d is None or not d.seal_scan_ok:
        raise ValidationError("Valid destination seal scan required first")
    if d.otp_verified:
        raise ValidationError("Delivery already completed")
    if d.otp_attempts >= 5:
        raise ValidationError("Too many wrong OTP attempts; re-scan the seal to issue a new OTP")
    if not d.otp_expires_at or d.otp_expires_at < utcnow():
        raise ValidationError("OTP expired; re-scan the seal to issue a new OTP")
    if not check_password_hash(d.otp_hash or "", (otp or "").strip()):
        d.otp_attempts += 1
        db.session.commit()
        raise ValidationError("Incorrect OTP")
    if not receiver_name:
        raise ValidationError("Receiver name is required")
    try:
        dq = float(delivered_qty)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Delivered quantity is required") from exc
    if dq < 0:
        raise ValidationError("Invalid delivered quantity")
    now = utcnow()
    d.otp_verified = True
    d.receiver_name, d.receiver_mobile = receiver_name, receiver_mobile
    d.delivered_qty, d.quality_ok, d.quality_remarks = dq, bool(quality_ok), quality_remarks
    d.signature_path, d.photo_document_id = signature_path, photo_document_id
    if lat is not None:
        d.lat, d.lng = lat, lng
    d.delivered_at = now
    order = sh.order
    tol = float(settings_service.get("quality.quantity_tolerance_pct"))
    qty_bad = fraud_service.on_delivery(d, order.quantity, tol)
    discrepancy = qty_bad or not d.quality_ok
    d.pod_hash = hash_obj({"pod": d.pod_no, "shipment": sh.shipment_no, "seal": sh.seal.seal_id, "qty": str(dq),
                           "receiver": receiver_name, "ts": now.isoformat(), "quality_ok": d.quality_ok})
    db.session.flush()
    lifecycle.transition(sh.seal, SealStatus.DELIVERED, actor, note=f"POD {d.pod_no}", lat=lat, lng=lng,
                         context={"shipment": sh, "delivery": d}, system=True)
    sh.status, sh.delivered_at = SS.DELIVERED, now
    sh.vehicle.available = sh.driver.available = True
    sh.driver.current_status = "AVAILABLE"
    t = sh.transporter
    t.trips_completed = (t.trips_completed or 0) + 1
    if sh.expected_delivery_at and now <= sh.expected_delivery_at + timedelta(
            minutes=int(settings_service.get("logistics.delay_grace_minutes"))):
        t.on_time_trips = (t.on_time_trips or 0) + 1
    t.rating = round(max(1.0, min(5.0, 5.0 * (t.on_time_trips or 0) / t.trips_completed - 0.2 * (sh.deviation_count or 0)
                                  + (0 if discrepancy else 0.2))), 2)
    _event(sh, "DELIVERED", f"Delivered {dq} {order.unit} to {receiver_name}", actor, lat, lng, validation="OK")
    ledger_service.anchor("DELIVERY_PROOF", "delivery", d.pod_no, {"pod": d.pod_no, "pod_hash": d.pod_hash})
    sale_service.set_status(order, SaleStatus.DELIVERED, actor, f"POD {d.pod_no}")
    audit_service.log("delivery_completed", "RECORD", d)
    if discrepancy:
        dtype = "QUANTITY" if qty_bad else "QUALITY"
        details = (f"delivered {dq} vs sealed {order.quantity} {order.unit}" if qty_bad else "") + \
                  (f" quality: {quality_remarks}" if not d.quality_ok else "")
        record_discrepancy(d, actor, dtype, details.strip())
    else:
        d.status = "VERIFIED"
        notification_service.notify([u for u in (order.farmer.user, order.buyer.user) if u], "delivery.completed",
                                    {"shipment_no": sh.shipment_no, "qty": dq, "unit": order.unit, "pod_no": d.pod_no},
                                    link=f"/shipments/{sh.id}")
        payment_service.settle_order(order, actor)
    _ = grievance_service
    return d


def record_discrepancy(d, actor, dtype, details):
    from app.services import grievance_service, payment_service, sale_service

    d.status = "DISCREPANCY"
    d.discrepancy_type, d.discrepancy_details = dtype, details
    order = d.order
    g = grievance_service.file(actor if actor and actor.role == "buyer" else (order.buyer.user or actor),
                               category="QUANTITY" if dtype == "QUANTITY" else "QUALITY" if dtype == "QUALITY" else "DELIVERY",
                               subject=f"Delivery discrepancy on {d.shipment.shipment_no}",
                               description=details or dtype, related_type="shipment", related_id=d.shipment_id,
                               related_ref=d.shipment.shipment_no, priority="HIGH", apmc_id=order.apmc_id)
    d.grievance_id = g.id
    sale_service.set_status(order, SaleStatus.DISPUTED, actor, f"Discrepancy {dtype}")
    try:
        payment_service.build_settlements(order, actor)
    except ValidationError:
        pass
    payment_service.hold_settlements(order, f"Delivery discrepancy - grievance {g.grievance_no}")
    notification_service.notify([u for u in (order.farmer.user, order.buyer.user) if u], "delivery.discrepancy",
                                {"shipment_no": d.shipment.shipment_no, "details": details, "grievance_no": g.grievance_no},
                                link=f"/grievances/{g.id}")
    audit_service.log("delivery_discrepancy", "RECORD", d, remarks=details)
    return g


def resolve_discrepancy(d, officer, accepted_qty=None, note=None):
    """After grievance decision: adjust (partial refund) or accept, then release settlement."""
    from app.services import payment_service, sale_service

    if not officer.can("grievance.manage"):
        raise PermissionDenied("Not authorised")
    if d.status != "DISCREPANCY":
        raise ValidationError("No open discrepancy")
    order = d.order
    if accepted_qty is not None and float(accepted_qty) < float(order.quantity):
        short = float(order.quantity) - float(accepted_qty)
        refund_amt = round(short * float(order.unit_price), 2)
        pay = order.payment
        # recompute settlement lines on accepted quantity
        for s in order.settlements:
            db.session.delete(s)
        db.session.flush()
        order.quantity = accepted_qty
        from app.services import fee_service

        calc = fee_service.compute(order.quantity, order.unit_price, order.fee_snapshot,
                                   order.fee_snapshot.get("distance_km", 0))
        old_payable = float(pay.amount)
        for k, v in calc.items():
            if k != "apmc_revenue":
                setattr(order, k, v)
        refund_amt = round(old_payable - float(order.buyer_payable), 2)
        if refund_amt > 0:
            r = payment_service.refund(pay, refund_amt, f"Short delivery {short} {order.unit}", officer)
            pay.amount = order.buyer_payable
            pay.escrow_status = "HELD"
            pay.status = "SUCCESS"
            _ = r
    d.status = "VERIFIED"
    sale_service.set_status(order, SaleStatus.DELIVERED, officer, note or "Discrepancy resolved")
    audit_service.log("discrepancy_resolved", "APPROVAL", d, remarks=note)
    payment_service.settle_order(order, officer)
    return d


def visible_shipments_query(user):
    from app.models.sale import SaleOrder
    from app.utils.permissions import Role

    q = Shipment.query
    party = user.party
    if user.role == Role.TRANSPORTER:
        return q.filter(Shipment.transporter_id == (party.id if party else -1))
    if user.role == Role.DRIVER:
        return q.filter(Shipment.driver_id == (party.id if party else -1))
    if user.role == Role.BUYER:
        return q.join(SaleOrder).filter(SaleOrder.buyer_id == (party.id if party else -1))
    if user.role == Role.FARMER:
        return q.join(SaleOrder).filter(SaleOrder.farmer_id == (party.id if party else -1))
    if user.apmc_id and user.role != Role.ADMIN:
        return q.join(SaleOrder).filter(SaleOrder.apmc_id == user.apmc_id)
    return q

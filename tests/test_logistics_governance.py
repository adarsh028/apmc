"""Transport assignment, tracking, delivery/POD, discrepancy, grievances, notifications, jobs, backups."""
from datetime import date, timedelta

import pytest

from app.services.errors import ValidationError


def test_assignment_validation(flow, db):
    from app.services import shipment_service

    order = flow.paid()
    opt = shipment_service.eligible_options(order)[0]
    t, d, v = opt["transporter"], opt["drivers"][0], opt["vehicles"][0]
    cap = v.capacity_kg
    v.capacity_kg = 100
    db.session.flush()
    probs = shipment_service.validate_assignment(order, t, d, v)
    assert any("capacity" in p for p in probs)
    v.capacity_kg = cap
    d.dl_valid_to = date.today() - timedelta(days=1)
    db.session.flush()
    with pytest.raises(ValidationError, match="licence"):
        shipment_service.assign(order, flow.officer, t.id, d.id, v.id)
    d.dl_valid_to = date.today() + timedelta(days=300)
    db.session.flush()
    sh = shipment_service.assign(order, flow.officer, t.id, d.id, v.id)
    assert sh.gate_pass_no and sh.distance_km > 0 and sh.status == "ASSIGNED"
    order2 = flow.paid()
    with pytest.raises(ValidationError, match="already assigned"):
        shipment_service.assign(order2, flow.officer, t.id, d.id, v.id)  # busy vehicle & driver


def test_buyer_cannot_assign_others_order(flow, users):
    from app.services import shipment_service
    from app.services.errors import PermissionDenied

    order = flow.paid()
    opt = shipment_service.eligible_options(order)[0]
    with pytest.raises(PermissionDenied):
        shipment_service.assign(order, users.buyer2, opt["transporter"].id, opt["drivers"][0].id, opt["vehicles"][0].id)


def test_tracking_eta_and_route_deviation(flow):
    from app.models import FraudAlert
    from app.services import shipment_service

    sh = flow.dispatched()
    assert sh.seal.status == "DISPATCHED" and sh.order.status == "IN_TRANSIT"
    mid = [(a + b) / 2 for a, b in zip(sh.route_waypoints[0], sh.route_waypoints[-1], strict=True)]
    pt = shipment_service.add_point(sh, mid[0], mid[1], "DEVICE", speed=40)
    assert sh.status == "IN_TRANSIT" and sh.seal.status == "IN_TRANSIT"
    assert pt.deviation_km < 1 and pt.remaining_km > 0 and sh.eta_at
    off = shipment_service.add_point(sh, mid[0] + 0.5, mid[1] + 0.5, "DEVICE")
    assert off.deviation_km > 10 and sh.deviation_count == 1
    assert FraudAlert.query.filter_by(anomaly_type="ROUTE_DEVIATION", entity_id=sh.id).count() == 1
    with pytest.raises(ValidationError):
        shipment_service.add_point(sh, 200, 0)


def test_tracking_rejected_before_dispatch(flow):
    from app.services import shipment_service

    sh = flow.assigned()
    with pytest.raises(ValidationError):
        shipment_service.add_point(sh, 20.9, 77.7)


def test_checkpoint_and_delay(flow, db):
    from app.services import shipment_service
    from app.utils.helpers import utcnow

    sh = flow.dispatched()
    scan = shipment_service.checkpoint(sh, flow.officer, sh.seal.seal_id, "Nandgaon toll", sh.origin_lat, sh.origin_lng)
    assert scan.result == "VALID"
    sh.expected_delivery_at = utcnow() - timedelta(hours=5)
    db.session.flush()
    assert shipment_service.check_delay(sh) and sh.is_delayed


def test_delivery_otp_rules(flow, db):
    from app.services import shipment_service

    sh = flow.dispatched()
    d, scan, otp = shipment_service.start_delivery(sh, flow.buyer_user, sh.seal.seal_id)
    assert scan.result == "VALID" and otp and len(otp) == 6 and d.otp_hash != otp
    wrong = "000000" if otp != "000000" else "111111"
    with pytest.raises(ValidationError, match="Incorrect"):
        shipment_service.complete_delivery(sh, flow.buyer_user, wrong, "R", 20, True)
    d.otp_attempts = 5
    db.session.flush()
    with pytest.raises(ValidationError, match="Too many"):
        shipment_service.complete_delivery(sh, flow.buyer_user, otp, "R", 20, True)
    d, _, otp = shipment_service.start_delivery(sh, flow.buyer_user, sh.seal.seal_id)  # re-scan issues new OTP
    from app.utils.helpers import utcnow

    d.otp_expires_at = utcnow() - timedelta(seconds=1)
    db.session.flush()
    with pytest.raises(ValidationError, match="expired"):
        shipment_service.complete_delivery(sh, flow.buyer_user, otp, "R", 20, True)
    d, _, otp = shipment_service.start_delivery(sh, flow.buyer_user, sh.seal.seal_id)
    shipment_service.complete_delivery(sh, flow.buyer_user, otp, "Receiver", float(sh.order.quantity), True)
    assert d.otp_verified and d.status == "CLOSED" and sh.order.status == "SETTLED"


def test_delivery_wrong_seal_no_otp(flow):
    from app.services import shipment_service

    sh = flow.dispatched()
    other = flow.active_seal()
    d, scan, otp = shipment_service.start_delivery(sh, flow.buyer_user, other.seal_id)
    assert scan.result == "MISMATCH" and otp is None and not d.seal_scan_ok


def test_discrepancy_grievance_hold_resolve_settle(flow, users):
    from app.models import Grievance
    from app.services import grievance_service, shipment_service

    sh = flow.delivered(qty=18.0)  # 2 qtl short on 20
    d, order = sh.delivery, sh.order
    g = db_get(Grievance, d.grievance_id)
    assert g.category == "QUANTITY" and g.priority == "HIGH"
    assert all(s.status == "ON_HOLD" for s in order.settlements)
    grievance_service.assign(g, flow.officer, flow.officer)
    grievance_service.decide(g, flow.officer, "PARTIAL", "Accept 18 qtl; refund shortfall")
    shipment_service.resolve_discrepancy(d, flow.officer, accepted_qty=18, note="per grievance decision")
    assert float(order.quantity) == 18 and order.status == "SETTLED" and order.seal.status == "COMPLETED"
    assert order.payment.refunds.count() == 1


def db_get(model, ident):
    from app.extensions import db

    return db.session.get(model, ident)


def test_grievance_workflow_and_sla(flow, users, db):
    from app.services import grievance_service
    from app.services.errors import PermissionDenied
    from app.utils.helpers import utcnow

    g = grievance_service.file(users.farmer, "PAYMENT", "Late payment", "Payment not received for my sale order")
    assert g.status == "OPEN" and g.sla_due_at
    with pytest.raises(PermissionDenied):
        grievance_service.assign(g, users.farmer, users.officer)
    grievance_service.assign(g, users.officer, users.officer2)
    grievance_service.add_note(g, users.officer2, "Checked bank statement")
    assert g.status == "INVESTIGATING"
    grievance_service.schedule_hearing(g, users.officer2, utcnow() + timedelta(days=1), "Farmer, Accounts", "Hearing")
    assert g.status == "HEARING"
    grievance_service.decide(g, users.officer2, "IN_FAVOUR_COMPLAINANT", "Release payment immediately")
    grievance_service.appeal(g, users.farmer, "Compensation for delay was not considered")
    assert g.status == "APPEALED"
    grievance_service.decide_appeal(g, users.officer, True, "Upheld")
    assert g.status == "CLOSED" and g.appeal_status == "UPHELD"
    g2 = grievance_service.file(users.buyer, "QUALITY", "Bad grade", "Grade lower than sealed grade")
    g2.sla_due_at = utcnow() - timedelta(hours=1)
    db.session.flush()
    assert grievance_service.mark_sla_breaches() >= 1 and g2.sla_breached
    stats = grievance_service.analytics()
    assert stats["total"] >= 2


def test_notifications_created_and_channels(flow, users):
    from app.models import Notification
    from app.services import notification_service

    before = Notification.query.count()
    notification_service.notify(users.farmer, "lot.verified", {"lot_no": "LOT-X"}, channels=["IN_APP", "SMS", "EMAIL"])
    rows = Notification.query.order_by(Notification.id.desc()).limit(3).all()
    assert Notification.query.count() == before + 3
    assert {n.channel for n in rows} == {"IN_APP", "SMS", "EMAIL"}
    assert all(n.status == "DELIVERED" for n in rows)
    assert any("LOT-X" in n.body for n in rows)
    # Marathi template (farmer prefers mr in seed)
    mr = notification_service.render("lot.verified", "IN_APP", "mr", {"lot_no": "L1"})
    assert "सत्यापित" in mr[1]


def test_jobs_run(app):
    from app.jobs.registry import run_job

    for name in ("close_auctions", "fraud_sweep", "seal_ledger_block", "grievance_sla", "shipment_delays",
                 "retry_notifications", "reconcile_payments"):
        r = run_job(name, "CLI")
        assert r.status == "SUCCESS", (name, r.output)


def test_backup_create_and_verify(app):
    from app.services import backup_service

    rec = backup_service.create_backup(None, note="test")
    assert rec.size_bytes > 0 and backup_service.verify_backup(rec)

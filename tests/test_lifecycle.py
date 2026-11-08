"""Seal lifecycle state machine, guards, seal integrity, fraud hooks."""
from datetime import date, timedelta

import pytest

from app.services.errors import LifecycleError, PermissionDenied, ValidationError


def test_illegal_transition_rejected(flow):
    from app.services import lifecycle

    seal = flow.active_seal()
    with pytest.raises(LifecycleError):
        lifecycle.transition(seal, "DISPATCHED", flow.officer)
    assert "PAYMENT_AUTHORIZED" not in lifecycle.allowed_targets(seal)
    assert set(lifecycle.allowed_targets(seal)) == {"LISTED", "SUSPENDED", "REVOKED"}


def test_activation_requires_attachment_and_permission(flow):
    from app.services import lifecycle, seal_service

    lot, insp = flow.inspected()
    seal = seal_service.generate(lot, insp, flow.inspector)
    assert seal.status == "GENERATED" and lot.status == "SEALED"
    lifecycle.transition(seal, "VERIFIED", flow.officer)
    with pytest.raises(LifecycleError) as e:
        lifecycle.transition(seal, "ACTIVE", flow.officer)
    assert any("attachment" in g for g in e.value.failed_guards)
    seal_service.attach(seal, flow.inspector)
    with pytest.raises(PermissionDenied):
        lifecycle.transition(seal, "ACTIVE", flow.farmer_user)  # farmers cannot activate seals
    lifecycle.transition(seal, "ACTIVE", flow.officer)
    assert seal.status == "ACTIVE" and seal.activated_at


def test_cannot_seal_uninspected_or_twice(flow):
    from app.services import seal_service

    lot = flow.lot()
    with pytest.raises(ValidationError):
        seal_service.generate(lot, None, flow.inspector)
    seal = flow.active_seal()
    with pytest.raises(ValidationError):
        seal_service.generate(seal.lot, seal.inspection, flow.inspector)


def test_seal_integrity_tamper(flow, db):
    from app.services import seal_service

    seal = flow.active_seal()
    assert seal_service.integrity(seal)["ok"]
    _, scan = seal_service.scan(seal.seal_id, "VERIFY", flow.officer)
    assert scan.result == "VALID"
    seal.payload_json = seal.payload_json.replace('"net_qty":"', '"net_qty":"9')
    db.session.flush()
    integ = seal_service.integrity(seal)
    assert not integ["hash_ok"] and not integ["signature_ok"]
    _, scan = seal_service.scan(seal.seal_id, "VERIFY", flow.officer)
    assert scan.result == "INVALID"


def test_seal_lookup_by_uid_url_and_hash_mismatch(flow):
    from app.services import seal_service

    seal = flow.active_seal()
    assert seal_service.find(seal.uid_code) is seal
    assert seal_service.find(seal_service.verify_url(seal)) is seal
    _, scan = seal_service.scan(seal.seal_id, "PUBLIC", None, presented_hash="deadbeef")
    assert scan.result == "MISMATCH"
    s, scan = seal_service.scan("SEAL-NOPE", "VERIFY", flow.officer)
    assert s is None and scan.result == "NOT_FOUND"


def test_rfid_seal_requires_unique_tag(flow):
    from app.services import seal_service

    lot, insp = flow.inspected()
    with pytest.raises(ValidationError):
        seal_service.generate(lot, insp, flow.inspector, "RFID", tag_id="12")
    seal = seal_service.generate(lot, insp, flow.inspector, "RFID", tag_id="E2:00:34:12:01:6F")
    assert seal.tag_id == "E2003412016F"
    assert seal_service.find("e2-00-34-12-01-6f") is seal


def test_duplicate_scan_fraud_auto_suspends(flow, db):
    from app.models import FraudAlert
    from app.services import seal_service

    seal = flow.active_seal()
    seal_service.scan(seal.seal_id, "VERIFY", flow.officer, lat=20.93, lng=77.75)
    seal_service.scan(seal.seal_id, "VERIFY", flow.officer, lat=19.99, lng=73.79)  # Nashik, seconds later
    alert = FraudAlert.query.filter_by(anomaly_type="DUPLICATE_SEAL", entity_id=seal.id).first()
    assert alert is not None and alert.risk_score >= 70
    assert seal.status == "SUSPENDED" and seal.status_before_suspension == "ACTIVE"


def test_suspend_reinstate_revoke_reissue(flow):
    from app.services import lifecycle, seal_service

    seal = flow.active_seal()
    with pytest.raises(LifecycleError):
        lifecycle.transition(seal, "SUSPENDED", flow.officer)  # reason required
    lifecycle.transition(seal, "SUSPENDED", flow.officer, note="Investigation")
    assert lifecycle.allowed_targets(seal) == ["ACTIVE", "REVOKED"]
    lifecycle.transition(seal, "ACTIVE", flow.officer)
    new = seal_service.reissue(seal, flow.officer, "Label damaged in rain")
    assert seal.status == "REVOKED" and new.previous_seal_id == seal.id and new.status == "ACTIVE"
    assert new.version == 2


def test_dispatch_blocked_without_payment(flow):
    from app.services import lifecycle

    order = flow.sold()
    seal = order.seal
    assert seal.status == "SOLD"
    with pytest.raises(LifecycleError):
        lifecycle.transition(seal, "DISPATCHED", flow.officer, system=True)
    checks = dict((n, ok) for n, ok, _ in lifecycle.dispatch_checks(seal, None))
    assert checks["Payment authorized (escrow held)"] is False


def test_dispatch_blocked_without_seal_scan_and_with_expired_docs(flow, db):
    from app.services import shipment_service

    sh = flow.assigned()
    with pytest.raises(ValidationError):
        shipment_service.authorize_dispatch(sh, flow.officer, sh.gate_pass_no)  # no pickup scan yet
    shipment_service.pickup_scan(sh, flow.officer, sh.seal.seal_id)
    sh.vehicle.insurance_valid_to = date.today() - timedelta(days=1)
    db.session.flush()
    with pytest.raises(LifecycleError) as e:
        shipment_service.authorize_dispatch(sh, flow.officer, sh.gate_pass_no)
    assert any("Insurance expired" in g for g in e.value.failed_guards)
    assert sh.seal.status == "PAYMENT_AUTHORIZED" and sh.dispatched_at is None


def test_dispatch_blocked_wrong_gate_pass_and_wrong_seal(flow):
    from app.services import shipment_service

    sh = flow.assigned()
    other = flow.active_seal()
    scan = shipment_service.pickup_scan(sh, flow.officer, other.seal_id)
    assert scan.result == "MISMATCH" and sh.status == "CONFIRMED"
    shipment_service.pickup_scan(sh, flow.officer, sh.seal.seal_id)
    with pytest.raises(ValidationError):
        shipment_service.authorize_dispatch(sh, flow.officer, "GP-WRONG")


def test_completed_blocked_with_open_discrepancy(flow):
    from app.services import lifecycle

    sh = flow.delivered(qty=float(15))  # short delivery of a 20 qtl lot
    order = sh.order
    assert sh.delivery.status == "DISCREPANCY" and order.status == "DISPUTED"
    assert all(s.status == "ON_HOLD" for s in order.settlements)
    with pytest.raises(LifecycleError):
        lifecycle.transition(order.seal, "COMPLETED", flow.officer, system=True)


def test_lot_status_follows_seal(flow):
    order = flow.paid()
    assert order.lot.status == "SOLD"
    sh = flow.dispatched(order)
    assert sh.lot.status == "DISPATCHED"

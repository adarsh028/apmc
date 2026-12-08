"""Stock corrections (loss, damage, shrinkage, found stock) - maker-checker, never silent."""
from app.extensions import db
from app.models.yard_ledger import StockAdjustment
from app.services import audit_service
from app.services.errors import LifecycleError, PermissionDenied, ValidationError
from app.services.yard import access, inventory, lots
from app.services.yard.inventory import TxnType
from app.utils.helpers import qty, to_decimal, utcnow
from app.utils.ids import next_id, year_scope

REASON_CODES = {"LOSS": -1, "DAMAGE": -1, "SHRINKAGE": -1, "FOUND": 1, "CORRECTION": 0}


def request_adjustment(actor, lot, delta, reason_code, reason):
    if not actor.can("yard.stock_adjust"):
        raise PermissionDenied("You do not have permission to request stock corrections")
    access.assert_lot_access(lot, actor)
    errors = {}
    d = to_decimal(delta)
    if d is None or d == 0:
        errors["delta_qty"] = "Enter a non-zero quantity (negative reduces stock)"
    if reason_code not in REASON_CODES:
        errors["reason_code"] = "invalid"
    if not (reason or "").strip():
        errors["reason"] = "required"
    if not errors:
        d = qty(d)
        sign = REASON_CODES[reason_code]
        if sign and (d > 0) != (sign > 0):
            errors["delta_qty"] = f"{reason_code.title()} must be {'a positive' if sign > 0 else 'a negative'} quantity"
    if errors:
        raise ValidationError("Please correct the highlighted fields", details=errors)
    if PENDING_FOR(lot).count():
        raise ValidationError("A correction for this lot is already awaiting approval")
    adj = StockAdjustment(adj_no=next_id("stockadj", year_scope(lot.apmc.code)), lot_id=lot.id, delta_qty=d,
                          reason_code=reason_code, reason=reason.strip()[:255], requested_by_id=actor.id)
    db.session.add(adj)
    db.session.flush()
    audit_service.log("stock_adjustment_requested", "RECORD", adj, user=actor, apmc_id=lot.apmc_id,
                      remarks=f"{lot.lot_no} {d} {reason_code}")
    return adj


def PENDING_FOR(lot):
    return StockAdjustment.query.filter_by(lot_id=lot.id, status="PENDING")


def decide(actor, adj, approve, note=None):
    if not actor.can("yard.stock_approve"):
        raise PermissionDenied("You do not have permission to approve stock corrections")
    access.assert_lot_access(adj.lot, actor)
    if adj.status != "PENDING":
        raise LifecycleError(f"{adj.adj_no} is already {adj.status}")
    if adj.requested_by_id == actor.id:
        raise PermissionDenied("The requester cannot approve their own stock correction (maker-checker)")
    if not approve and not (note or "").strip():
        raise ValidationError("A reason is required to reject", details={"note": "required"})
    adj.decided_by_id, adj.decided_at, adj.decision_note = actor.id, utcnow(), (note or None) and note[:255]
    if approve:
        inventory.adjust_base(adj.lot, adj.delta_qty, TxnType.STOCK_CORRECTION, f"{adj.reason_code}: {adj.reason}",
                              actor, "stock_adjustment", adj.id, key=f"ADJ:{adj.id}")
        lots.refresh_status(adj.lot)
    adj.status = "APPROVED" if approve else "REJECTED"
    audit_service.log("stock_adjustment_" + adj.status.lower(), "APPROVAL", adj, user=actor, apmc_id=adj.lot.apmc_id,
                      remarks=f"{adj.lot.lot_no} {adj.delta_qty}")
    return adj

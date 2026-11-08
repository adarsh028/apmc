"""Digital seal lifecycle state machine.

`transition()` is the ONLY way a seal changes status. For every transition it:
  1. checks the move is allowed,
  2. evaluates guard conditions (APMC authorization, conditional dispatch, conditional settlement ...),
  3. writes a SealEvent, 4. anchors the event on the ledger, 5. writes the audit trail,
  6. syncs the produce-lot status, 7. notifies stakeholders.
All inside the caller's DB transaction - if anything fails, nothing is persisted.
"""
from datetime import timedelta

from app.extensions import db
from app.models.seal import SealEvent, SealStatus
from app.services import audit_service, ledger_service
from app.services.errors import LifecycleError, PermissionDenied
from app.utils.helpers import utcnow

S = SealStatus

TRANSITIONS = {
    S.GENERATED: [S.VERIFIED],
    S.VERIFIED: [S.ACTIVE],
    S.ACTIVE: [S.LISTED],
    S.LISTED: [S.AUCTIONED, S.ACTIVE],
    S.AUCTIONED: [S.SOLD, S.ACTIVE],
    S.SOLD: [S.PAYMENT_AUTHORIZED, S.ACTIVE],
    S.PAYMENT_AUTHORIZED: [S.DISPATCHED, S.ACTIVE],
    S.DISPATCHED: [S.IN_TRANSIT, S.DELIVERED],
    S.IN_TRANSIT: [S.DELIVERED],
    S.DELIVERED: [S.COMPLETED],
    S.COMPLETED: [],
    S.REVOKED: [],
}
SUSPENDABLE = [S.GENERATED, S.VERIFIED, S.ACTIVE, S.LISTED, S.AUCTIONED, S.SOLD, S.PAYMENT_AUTHORIZED,
               S.DISPATCHED, S.IN_TRANSIT, S.DELIVERED]
REVOCABLE = [S.GENERATED, S.VERIFIED, S.ACTIVE, S.LISTED, S.AUCTIONED, S.SOLD, S.SUSPENDED]

# which permission an (interactive) actor needs for each target state
REQUIRED_PERMISSION = {
    S.VERIFIED: "seal.issue",
    S.ACTIVE: "seal.issue",
    S.LISTED: "auction.manage",
    S.SUSPENDED: "seal.revoke",
    S.REVOKED: "seal.revoke",
}

LOT_STATUS_FOR = {
    S.GENERATED: "SEALED", S.VERIFIED: "SEALED", S.ACTIVE: "SEALED", S.LISTED: "LISTED", S.AUCTIONED: "LISTED",
    S.SOLD: "SOLD", S.PAYMENT_AUTHORIZED: "SOLD", S.DISPATCHED: "DISPATCHED", S.IN_TRANSIT: "DISPATCHED",
    S.DELIVERED: "DELIVERED", S.COMPLETED: "COMPLETED",
}

EVENT_NAMES = {
    S.VERIFIED: "SEAL_VERIFIED", S.ACTIVE: "SEAL_ACTIVATED", S.LISTED: "SEAL_LISTED", S.AUCTIONED: "SEAL_AUCTIONED",
    S.SOLD: "SEAL_SOLD", S.PAYMENT_AUTHORIZED: "SEAL_PAYMENT_AUTHORIZED", S.DISPATCHED: "SEAL_DISPATCHED",
    S.IN_TRANSIT: "SEAL_IN_TRANSIT", S.DELIVERED: "SEAL_DELIVERED", S.COMPLETED: "SEAL_COMPLETED",
    S.SUSPENDED: "SEAL_SUSPENDED", S.REVOKED: "SEAL_REVOKED",
}


# ====================================================================== guards
def _g_verified(seal, ctx):
    from app.services import seal_service

    errs = []
    integ = seal_service.integrity(seal)
    if not integ["ok"]:
        errs.append("Seal payload hash/signature verification failed")
    insp = seal.inspection
    if not insp or insp.status != "APPROVED" or insp.result != "PASS":
        errs.append("Inspection report must be approved with result PASS")
    if seal.lot.farmer.status != "APPROVED":
        errs.append("Farmer registration is not approved")
    return errs


def _g_active(seal, ctx):
    errs = []
    if not seal.attached_at:
        errs.append("Physical attachment of seal labels/tags has not been recorded")
    if seal.lot.farmer.status != "APPROVED":
        errs.append("Farmer registration is not approved")
    if seal.lot.source_location and seal.lot.source_location.status != "APPROVED":
        errs.append("Source location is not authorised by APMC")
    return errs


def _g_listed(seal, ctx):
    from app.models.auction import Auction, AuctionStatus

    errs = []
    if seal.lot.farmer.status != "APPROVED":
        errs.append("Farmer is not approved / suspended")
    open_auction = Auction.query.filter(Auction.seal_id == seal.id,
                                        Auction.status.in_(AuctionStatus.OPEN_STATES)).first()
    if open_auction is None:
        errs.append("An APMC-approved auction/offer window must exist for the lot")
    return errs


def _g_auctioned(seal, ctx):
    a = ctx.get("auction")
    if not a or not a.winning_bid_id:
        return ["Auction must be closed with a valid winning bid"]
    if float(a.winning_bid.amount) < float(a.reserve_price):
        return ["Winning bid is below the reserve price"]
    return []


def _g_sold(seal, ctx):
    from app.services import settings_service

    a = ctx.get("auction")
    errs = []
    if not a or a.farmer_decision != "ACCEPTED":
        errs.append("Farmer has not accepted the winning bid")
    if settings_service.get("workflow.require_apmc_auction_approval") and (not a or a.apmc_decision != "APPROVED"):
        errs.append("APMC has not approved the auction result")
    buyer = a.winning_bid.buyer if a and a.winning_bid else None
    if buyer is None or buyer.status != "APPROVED":
        errs.append("Winning buyer is not an approved trader")
    elif not buyer.licence_valid():
        errs.append("Winning buyer's APMC trader licence is not valid")
    return errs


def _g_payment_authorized(seal, ctx):
    order = ctx.get("order")
    pay = ctx.get("payment")
    errs = []
    if order is None:
        return ["Sale order not found"]
    if pay is None or pay.status != "SUCCESS":
        errs.append("Buyer payment has not succeeded")
    elif pay.escrow_status != "HELD":
        errs.append("Payment is not held in escrow")
    elif abs(float(pay.amount) - float(order.buyer_payable)) > 0.01:
        errs.append("Paid amount does not equal amount payable")
    return errs


def dispatch_checks(seal, shipment):
    """Conditional dispatch: buyer, payment, transporter, driver, vehicle and seal all verified.
    Returns list of (check, ok, detail) so the gate screen can show a checklist."""
    from app.models.seal import SealScan
    from app.services import fraud_service

    checks = []
    order = shipment.order if shipment else None
    pay = order.payment if order else None
    checks.append(("Sale order linked to seal", bool(order and order.seal_id == seal.id), order.order_no if order else "-"))
    checks.append(("Buyer approved & licence valid", bool(order and order.buyer.status == "APPROVED" and
                                                          order.buyer.licence_valid()),
                   order.buyer.business_name if order else "-"))
    checks.append(("Payment authorized (escrow held)", bool(pay and pay.status == "SUCCESS" and pay.escrow_status == "HELD"),
                   pay.txn_no if pay else "no payment"))
    if shipment:
        t, d, v = shipment.transporter, shipment.driver, shipment.vehicle
        checks.append(("Transporter approved", t.status == "APPROVED", t.name))
        checks.append(("Driver approved & licence valid", d.status == "APPROVED" and d.documents_valid(),
                       f"{d.name} DL valid to {d.dl_valid_to}"))
        vi = v.document_issues()
        checks.append(("Vehicle approved & documents valid", v.status == "APPROVED" and not vi,
                       ", ".join(vi) if vi else v.reg_no))
        checks.append(("Vehicle capacity sufficient", float(v.capacity_kg) >= float(shipment.load_kg),
                       f"{shipment.load_kg} kg load / {v.capacity_kg} kg capacity"))
        checks.append(("Transport assignment confirmed", shipment.confirmed_at is not None,
                       shipment.status))
        last_scan = (SealScan.query.filter(SealScan.seal_id == seal.id, SealScan.scan_type.in_(["PICKUP", "GATE"]),
                                           SealScan.shipment_id == shipment.id)
                     .order_by(SealScan.id.desc()).first())
        checks.append(("Seal scanned at pickup/gate and valid",
                       bool(last_scan and last_scan.result == "VALID" and
                            last_scan.created_at >= utcnow() - timedelta(hours=12)),
                       last_scan.result if last_scan else "not scanned"))
        gp_ok = bool(shipment.gate_pass_no and (shipment.gate_pass_valid_until is None or
                                                shipment.gate_pass_valid_until >= utcnow()))
        checks.append(("Gate pass valid", gp_ok, shipment.gate_pass_no or "-"))
    else:
        checks.append(("Transport assigned", False, "no shipment"))
    crit = fraud_service.open_critical_alerts("seal", seal.id)
    checks.append(("No open critical fraud alert on seal", not crit, ", ".join(a.alert_no for a in crit) or "none"))
    return checks


def _g_dispatched(seal, ctx):
    return [f"{name}: {detail}" for name, ok, detail in dispatch_checks(seal, ctx.get("shipment")) if not ok]


def _g_in_transit(seal, ctx):
    sh = ctx.get("shipment")
    if not sh or not sh.dispatched_at:
        return ["Shipment has not been dispatched through the gate"]
    return []


def _g_delivered(seal, ctx):
    d = ctx.get("delivery")
    errs = []
    if d is None:
        return ["Delivery record missing"]
    if not d.seal_scan_ok:
        errs.append("Destination seal scan not valid")
    if not d.otp_verified:
        errs.append("Delivery OTP not verified")
    if d.delivered_qty is None:
        errs.append("Delivered quantity not recorded")
    return errs


def _g_completed(seal, ctx):
    """Conditional settlement: delivery verified without open discrepancy and all settlements paid."""
    order = ctx.get("order")
    errs = []
    if order is None:
        return ["Sale order not found"]
    d = order.shipment.delivery if order.shipment else None
    if d is None or d.status not in ("VERIFIED", "CLOSED"):
        errs.append("Delivery not verified (or discrepancy unresolved)")
    pending = [s for s in order.settlements if s.status != "PAID"]
    if not list(order.settlements):
        errs.append("Settlements have not been generated")
    elif pending:
        errs.append(f"{len(pending)} settlement(s) not yet paid")
    return errs


def _g_revoked(seal, ctx):
    from app.models.auction import Auction, AuctionStatus

    errs = []
    if not ctx.get("note"):
        errs.append("A revocation reason is required")
    live = Auction.query.filter(Auction.seal_id == seal.id,
                                Auction.status.in_(AuctionStatus.OPEN_STATES + [AuctionStatus.AWAITING_FARMER,
                                                                                AuctionStatus.AWAITING_APMC])).first()
    if live and not ctx.get("system"):
        errs.append(f"Cancel open auction {live.auction_no} before revoking")
    return errs


def _g_suspended(seal, ctx):
    return [] if ctx.get("note") else ["A suspension reason is required"]


GUARDS = {
    S.VERIFIED: [_g_verified],
    S.ACTIVE: [_g_active],
    S.LISTED: [_g_listed],
    S.AUCTIONED: [_g_auctioned],
    S.SOLD: [_g_sold],
    S.PAYMENT_AUTHORIZED: [_g_payment_authorized],
    S.DISPATCHED: [_g_dispatched],
    S.IN_TRANSIT: [_g_in_transit],
    S.DELIVERED: [_g_delivered],
    S.COMPLETED: [_g_completed],
    S.REVOKED: [_g_revoked],
    S.SUSPENDED: [_g_suspended],
}


def allowed_targets(seal):
    if seal.status == S.SUSPENDED:
        return [seal.status_before_suspension, S.REVOKED] if seal.status_before_suspension else [S.REVOKED]
    targets = list(TRANSITIONS.get(seal.status, []))
    if seal.status in SUSPENDABLE:
        targets.append(S.SUSPENDED)
    if seal.status in REVOCABLE:
        targets.append(S.REVOKED)
    return targets


def _build_ctx(seal, extra):
    from app.models.auction import Auction
    from app.models.sale import SaleOrder

    ctx = dict(extra or {})
    if "auction" not in ctx:
        ctx["auction"] = Auction.query.filter_by(seal_id=seal.id).order_by(Auction.id.desc()).first()
    if "order" not in ctx:
        ctx["order"] = SaleOrder.query.filter(SaleOrder.seal_id == seal.id,
                                              SaleOrder.status != "CANCELLED").order_by(SaleOrder.id.desc()).first()
    order = ctx["order"]
    if "payment" not in ctx and order is not None:
        ctx["payment"] = order.payment
    if "shipment" not in ctx and order is not None:
        ctx["shipment"] = order.shipment
    if "delivery" not in ctx and ctx.get("shipment") is not None:
        ctx["delivery"] = ctx["shipment"].delivery
    return ctx


def check(seal, to_status, context=None):
    """Return list of guard failures for a prospective transition (no side effects)."""
    if to_status not in allowed_targets(seal):
        return [f"Transition {seal.status} -> {to_status} is not permitted"]
    if seal.status == S.SUSPENDED and to_status == seal.status_before_suspension:
        return []
    ctx = _build_ctx(seal, context)
    errs = []
    for g in GUARDS.get(to_status, []):
        errs.extend(g(seal, ctx))
    return errs


def transition(seal, to_status, actor, *, note=None, meta=None, lat=None, lng=None, location_label=None,
               context=None, system=False):
    from_status = seal.status
    if actor is not None and not system:
        perm = REQUIRED_PERMISSION.get(to_status)
        if perm and not actor.can(perm):
            raise PermissionDenied(f"You are not authorised to move a seal to {to_status}")
    ctx = dict(context or {})
    ctx["note"] = note
    ctx["system"] = system
    errs = check(seal, to_status, ctx)
    if errs:
        audit_service.log("seal_transition_blocked", "SEAL", seal, result="DENIED",
                          remarks=f"{from_status}->{to_status}: " + "; ".join(errs), user=actor)
        raise LifecycleError(f"Cannot move seal {seal.seal_id} from {from_status} to {to_status}: " + "; ".join(errs),
                             failed_guards=errs)

    reinstated = from_status == S.SUSPENDED and to_status != S.REVOKED
    if to_status == S.SUSPENDED:
        seal.status_before_suspension = from_status
    if reinstated:
        seal.status_before_suspension = None
    if to_status == S.REVOKED:
        seal.revocation_reason = note
    if to_status == S.ACTIVE and not seal.activated_at:
        seal.activated_at = utcnow()
    seal.status = to_status

    now = utcnow()
    event_name = "SEAL_REINSTATED" if reinstated else EVENT_NAMES.get(to_status, f"SEAL_{to_status}")
    entry = ledger_service.anchor(event_name, "seal", seal.seal_id, {
        "seal_id": seal.seal_id, "from": from_status, "to": to_status, "payload_hash": seal.payload_hash,
        "ts": now.isoformat(), "meta": meta or {},
    })
    db.session.add(SealEvent(seal_id=seal.id, event_type=event_name.replace("SEAL_", ""), from_status=from_status,
                             to_status=to_status, actor_id=getattr(actor, "id", None),
                             actor_role=getattr(actor, "role", "system"), lat=lat, lng=lng,
                             location_label=location_label, note=(note or "")[:255] or None, meta=meta,
                             ledger_entry_id=entry.id, created_at=now))
    audit_service.log(f"seal_{to_status.lower()}", "SEAL", seal, changes=[f"status:{from_status}->{to_status}"],
                      remarks=note, user=actor)

    lot_status = LOT_STATUS_FOR.get(to_status)
    if to_status == S.REVOKED:
        lot_status = None
    if lot_status and seal.lot.status != lot_status:
        from app.services import produce_service

        produce_service.set_status(seal.lot, lot_status, actor, f"Seal {seal.seal_id}: {to_status}")

    _notify(seal, to_status, note)
    return seal


def _notify(seal, to_status, note):
    from app.services import notification_service

    users = []
    if seal.lot.farmer.user:
        users.append(seal.lot.farmer.user)
    ctx = _build_ctx(seal, {})
    order = ctx.get("order")
    if order and order.buyer.user and to_status in (S.PAYMENT_AUTHORIZED, S.DISPATCHED, S.IN_TRANSIT, S.DELIVERED,
                                                    S.COMPLETED, S.SUSPENDED, S.REVOKED):
        users.append(order.buyer.user)
    if users:
        notification_service.notify(users, "seal.status", {
            "seal_id": seal.seal_id, "lot_no": seal.lot.lot_no, "status": S.LABELS.get(to_status, to_status),
            "note": note or "",
        }, link=f"/seals/{seal.seal_id}")

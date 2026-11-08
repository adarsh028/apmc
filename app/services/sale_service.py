"""Module 11 - Transaction & sale management: sale orders, contracts, invoices, amendments, cancellation."""
from datetime import timedelta

from app.extensions import db
from app.models.sale import Invoice, SaleAmendment, SaleOrder, SaleStatus, SaleStatusHistory
from app.models.seal import SealStatus
from app.services import audit_service, fee_service, ledger_service, notification_service, settings_service
from app.services.errors import PermissionDenied, ValidationError
from app.utils.crypto import canonical_json, hash_obj, sha256_hex, sign
from app.utils.geo import haversine_km
from app.utils.helpers import money, utcnow
from app.utils.ids import next_id

ROAD_FACTOR = 1.25  # straight-line -> road distance approximation


def set_status(order, status, actor=None, note=None):
    old = order.status
    if old == status:
        return order
    order.status = status
    db.session.add(SaleStatusHistory(order_id=order.id, from_status=old, to_status=status,
                                     actor_id=getattr(actor, "id", None), note=(note or "")[:255], created_at=utcnow()))
    return order


def estimate_distance_km(lot, buyer):
    if buyer.lat is None or lot.source_lat is None:
        return 0.0
    return round(haversine_km(lot.source_lat, lot.source_lng, buyer.lat, buyer.lng) * ROAD_FACTOR, 1)


def create_from_auction(a, actor):
    lot, bid, buyer = a.lot, a.winning_bid, a.winning_bid.buyer
    cfg = fee_service.get_config(lot.apmc_id, lot.commodity_id)
    if cfg is None:
        raise ValidationError("No fee configuration is effective for this APMC/commodity - contact APMC admin")
    snap = fee_service.snapshot(cfg)
    distance = estimate_distance_km(lot, buyer)
    snap["distance_km"] = distance
    calc = fee_service.compute(a.quantity, bid.amount, snap, distance)
    order = SaleOrder(order_no=next_id("sale", lot.apmc.code + "-" + utcnow().strftime("%y")), auction_id=a.id,
                      lot_id=lot.id, seal_id=a.seal_id, farmer_id=lot.farmer_id, buyer_id=buyer.id,
                      apmc_id=lot.apmc_id, commodity_id=lot.commodity_id, quantity=a.quantity, unit=a.unit,
                      unit_price=bid.amount, fee_snapshot=snap, delivery_address=buyer.address,
                      delivery_lat=buyer.lat, delivery_lng=buyer.lng, status=SaleStatus.CREATED,
                      payment_due_at=utcnow() + timedelta(hours=int(settings_service.get("payment.due_hours"))),
                      **{k: v for k, v in calc.items() if k != "apmc_revenue"})
    db.session.add(order)
    db.session.flush()
    set_status(order, SaleStatus.CREATED, actor, f"Created from auction {a.auction_no}")
    lot.sold_qty = a.quantity
    _generate_contract(order)
    # block buyer exposure until paid
    from app.services import buyer_service

    buyer_service.block_amount(buyer, order.buyer_payable, order.order_no, actor)
    set_status(order, SaleStatus.PAYMENT_PENDING, actor, "Awaiting buyer payment")
    audit_service.log("sale_order_created", "RECORD", order, new=order)
    ctx = {"order_no": order.order_no, "qty": order.quantity, "unit": order.unit, "price": order.unit_price,
           "amount": f"{order.buyer_payable:,.2f}", "due": f"{order.payment_due_at:%d-%m-%Y %H:%M}"}
    if buyer.user:
        notification_service.notify(buyer.user, "sale.created", ctx, link=f"/orders/{order.id}")
    if lot.farmer.user:
        notification_service.notify(lot.farmer.user, "sale.created", {**ctx, "amount": f"{order.farmer_net:,.2f} (net to you)"},
                                    link=f"/orders/{order.id}")
    return order


def contract_terms(order):
    return {
        "contract_no": order.contract_no, "order_no": order.order_no, "apmc": order.apmc.code,
        "seal_id": order.seal.seal_id, "lot_no": order.lot.lot_no, "commodity": order.commodity.code,
        "grade": order.lot.grade.code if order.lot.grade else None, "quantity": str(order.quantity), "unit": order.unit,
        "unit_price": str(order.unit_price), "gross": str(order.gross_amount), "buyer_payable": str(order.buyer_payable),
        "farmer_net": str(order.farmer_net), "farmer": order.farmer.farmer_code, "buyer": order.buyer.buyer_code,
        "fee_snapshot": order.fee_snapshot, "payment_due": order.payment_due_at.isoformat(timespec="minutes"),
        "terms": [
            "Produce is sold as sealed under the referenced APMC digital seal and inspection report.",
            "Buyer shall pay the amount payable into the APMC escrow before the payment due time.",
            "Dispatch is permitted only after payment authorization and APMC gate verification.",
            "Farmer settlement is released after verified delivery; quantity tolerance as per APMC rules.",
            "Disputes are resolved through the APMC grievance and dispute resolution mechanism.",
        ],
    }


def _generate_contract(order):
    order.contract_no = order.order_no.replace("SO-", "CTR-")
    canon = canonical_json(contract_terms(order))
    order.contract_hash = sha256_hex(canon)
    order.contract_signature, _ = sign(canon, "apmc")
    ledger_service.anchor("CONTRACT_SIGNED", "order", order.order_no,
                          {"contract_no": order.contract_no, "hash": order.contract_hash})


def issue_invoices(order):
    """Tax invoice (buyer), farmer bill (patti) and APMC fee receipt - issued on payment."""
    if order.invoices.count():
        return order.invoices.all()
    now = utcnow()
    rows = []
    buyer_lines = [
        ["Produce value", f"{order.quantity} {order.unit} x Rs {order.unit_price}", str(order.gross_amount)],
        ["APMC market fee", order.fee_snapshot.get("market_fee_pct") + "%", str(order.market_fee)],
        ["Supervision cess", order.fee_snapshot.get("supervision_cess_pct") + "%", str(order.statutory_charges)],
        ["GST on fee", order.fee_snapshot.get("gst_pct_on_fee") + "%", str(order.gst_on_fee)],
        ["Transport", f"{order.fee_snapshot.get('distance_km', 0)} km", str(order.transport_charges)],
    ]
    farmer_lines = [
        ["Gross sale value", "", str(order.gross_amount)],
        ["Less: handling (hamali)", "", "-" + str(order.handling_charges)],
        ["Less: weighing", "", "-" + str(order.weighing_charges)],
        ["Less: other deductions", "", "-" + str(order.other_deductions)],
    ]
    fee_lines = [["Market fee", "", str(order.market_fee)], ["Supervision cess", "", str(order.statutory_charges)],
                 ["GST on fee", "", str(order.gst_on_fee)]]
    for itype, ptype, pid, amount, lines in (
        ("TAX_INVOICE", "buyer", order.buyer_id, order.buyer_payable, buyer_lines),
        ("FARMER_BILL", "farmer", order.farmer_id, order.farmer_net, farmer_lines),
        ("FEE_RECEIPT", "apmc", order.apmc_id, money(order.market_fee + order.statutory_charges + order.gst_on_fee), fee_lines),
    ):
        inv = Invoice(invoice_no=next_id("invoice", order.apmc.code + "-" + itype[:3]), order_id=order.id,
                      invoice_type=itype, party_type=ptype, party_id=pid, amount=amount, lines=lines, issued_at=now)
        inv.checksum = hash_obj({"no": inv.invoice_no, "order": order.order_no, "amount": str(amount), "lines": lines})
        db.session.add(inv)
        rows.append(inv)
    db.session.flush()
    return rows


AMENDABLE_FIELDS = {"quantity", "unit_price", "delivery_address"}


def request_amendment(order, user, field, new_value, reason):
    if field not in AMENDABLE_FIELDS and field != "CANCEL":
        raise ValidationError("Field cannot be amended")
    if order.status not in (SaleStatus.CREATED, SaleStatus.PAYMENT_PENDING):
        raise ValidationError("Amendments are only possible before payment")
    if not reason:
        raise ValidationError("Reason is required")
    if user.role not in ("farmer", "buyer") and not user.can("sale.manage"):
        raise PermissionDenied("Not a party to this order")
    if field == "quantity":
        v = float(new_value)
        if v <= 0 or v > float(order.lot.quantity):
            raise ValidationError("Quantity must be positive and not exceed the sealed lot quantity")
    if field == "unit_price" and float(new_value) <= 0:
        raise ValidationError("Price must be positive")
    am = SaleAmendment(order_id=order.id, field=field, old_value=str(getattr(order, field, "") if field != "CANCEL" else ""),
                       new_value=str(new_value or ""), reason=reason, requested_by_id=user.id)
    db.session.add(am)
    audit_service.log("sale_amendment_requested", "RECORD", am, remarks=reason)
    return am


def decide_amendment(am, officer, approve, note=None):
    if not officer.can("sale.manage"):
        raise PermissionDenied("Not authorised")
    if am.status != "PENDING":
        raise ValidationError("Already decided")
    am.status = "APPROVED" if approve else "REJECTED"
    am.decided_by_id, am.decided_at, am.decision_note = officer.id, utcnow(), note
    order = am.order
    if approve:
        if am.field == "CANCEL":
            cancel(order, officer, am.reason)
        else:
            from app.services import buyer_service

            buyer_service.unblock_amount(order.buyer, order.buyer_payable, order.order_no + "-AMD", officer)
            if am.field == "delivery_address":
                order.delivery_address = am.new_value
            else:
                setattr(order, am.field, am.new_value)
                calc = fee_service.compute(order.quantity, order.unit_price, order.fee_snapshot,
                                           order.fee_snapshot.get("distance_km", 0))
                for k, v in calc.items():
                    if k != "apmc_revenue":
                        setattr(order, k, v)
                _generate_contract(order)
            buyer_service.block_amount(order.buyer, order.buyer_payable, order.order_no + "-AMD", officer)
    audit_service.log("sale_amendment_decided", "APPROVAL", am, remarks=note)
    return am


def cancel(order, actor, reason):
    """Cancel before dispatch. Paid orders are refunded; seal returns to ACTIVE for relisting."""
    from app.services import buyer_service, lifecycle, payment_service

    if order.status in (SaleStatus.IN_TRANSIT, SaleStatus.DELIVERED, SaleStatus.SETTLED, SaleStatus.CANCELLED):
        raise ValidationError(f"Order in status {order.status} cannot be cancelled")
    if not reason:
        raise ValidationError("Reason is required")
    sh = order.shipment
    if sh and sh.dispatched_at:
        raise ValidationError("Consignment already dispatched")
    pay = order.payment
    if pay and pay.status == "SUCCESS" and pay.escrow_status == "HELD":
        payment_service.refund(pay, pay.amount, f"Order cancelled: {reason}", actor)
    elif order.status in (SaleStatus.CREATED, SaleStatus.PAYMENT_PENDING):
        buyer_service.unblock_amount(order.buyer, order.buyer_payable, order.order_no + "-CXL", actor)
    if sh:
        sh.status = "CANCELLED"
        sh.cancel_reason = reason
        sh.vehicle.available = True
        sh.driver.available = True
    order.cancel_reason = reason
    order.cancelled_by_id = getattr(actor, "id", None)
    set_status(order, SaleStatus.CANCELLED, actor, reason)
    for inv in order.invoices:
        inv.cancelled = True
    if order.seal.status in (SealStatus.SOLD, SealStatus.PAYMENT_AUTHORIZED):
        lifecycle.transition(order.seal, SealStatus.ACTIVE, actor, note=f"Sale {order.order_no} cancelled: {reason}",
                             system=True)
    audit_service.log("sale_cancelled", "APPROVAL", order, remarks=reason)
    users = [u for u in (order.buyer.user, order.farmer.user) if u]
    notification_service.notify(users, "sale.cancelled", {"order_no": order.order_no, "reason": reason},
                                link=f"/orders/{order.id}")
    return order


def visible_orders_query(user):
    from app.utils.permissions import Role

    q = SaleOrder.query
    party = user.party
    if user.role == Role.FARMER:
        return q.filter(SaleOrder.farmer_id == (party.id if party else -1))
    if user.role == Role.BUYER:
        return q.filter(SaleOrder.buyer_id == (party.id if party else -1))
    if user.role == Role.TRANSPORTER:
        from app.models.shipment import Shipment

        return q.join(Shipment, Shipment.order_id == SaleOrder.id).filter(
            Shipment.transporter_id == (party.id if party else -1))
    if user.apmc_id and user.role != Role.ADMIN:
        return q.filter(SaleOrder.apmc_id == user.apmc_id)
    return q


def expire_unpaid():
    """Scheduled: cancel orders whose payment window lapsed (buyer deposit forfeiture is recorded)."""
    from app.services import buyer_service

    n = 0
    for o in SaleOrder.query.filter(SaleOrder.status == SaleStatus.PAYMENT_PENDING,
                                    SaleOrder.payment_due_at < utcnow()).all():
        pay = o.payment
        if pay and pay.status in ("PENDING", "INITIATED"):
            continue
        cancel(o, None, "Payment not received within the due time")
        buyer_service.forfeit_deposit(o.buyer, min(float(o.buyer.security_deposit or 0),
                                                   float(o.gross_amount) * 0.01), o.order_no, None)
        n += 1
    return n

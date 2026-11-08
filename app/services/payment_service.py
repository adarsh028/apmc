"""Module 12 - Payment & settlement: gateway payments, signed webhooks, escrow, reconciliation,
conditional settlement (farmer / APMC / transporter), payouts, refunds and retries."""
from app.extensions import db
from app.integrations import get_adapter, log_call
from app.models.farmer import BankAccount
from app.models.payment import Payment, PaymentEvent, ReconciliationRun, Refund, Settlement
from app.models.sale import SaleStatus
from app.models.seal import SealStatus
from app.services import audit_service, fraud_service, ledger_service, lifecycle, notification_service
from app.services.errors import PermissionDenied, ValidationError
from app.utils.crypto import decrypt_field
from app.utils.helpers import money, utcnow
from app.utils.ids import next_id

METHODS = ["UPI", "NEFT", "RTGS", "NETBANK"]


def gateway():
    return get_adapter("payment")


def initiate(order, buyer_user, method, payer_vpa=None):
    from app.services import sale_service

    if order.status != SaleStatus.PAYMENT_PENDING:
        raise ValidationError(f"Order is not awaiting payment (status {order.status})")
    if buyer_user.role != "buyer" or not buyer_user.party or buyer_user.party.id != order.buyer_id:
        if not buyer_user.can("payment.manage"):
            raise PermissionDenied("Only the purchasing buyer can pay for this order")
    if method not in METHODS:
        raise ValidationError("Choose a valid payment method")
    if method == "UPI" and payer_vpa and "@" not in payer_vpa:
        raise ValidationError("Invalid UPI ID")
    pending = Payment.query.filter(Payment.order_id == order.id, Payment.status.in_(["INITIATED", "PENDING"])).first()
    if pending:
        return pending
    previous_failed = Payment.query.filter_by(order_id=order.id, status="FAILED").count()
    gw = gateway()
    txn_no = next_id("payment", utcnow().strftime("%Y%m"))
    res = log_call("payment", "create_order", gw.name,
                   lambda: gw.create_order(txn_no, order.buyer_payable, method, {"buyer": order.buyer.buyer_code}),
                   txn_no)
    if not res.ok:
        raise ValidationError(f"Payment could not be initiated: {res.message}")
    pay = Payment(txn_no=txn_no, order_id=order.id, buyer_id=order.buyer_id, amount=order.buyer_payable,
                  method=method, gateway=gw.name, gateway_order_id=res.reference, payer_vpa=payer_vpa,
                  status="PENDING", attempts=previous_failed + 1)
    db.session.add(pay)
    db.session.flush()
    db.session.add(PaymentEvent(payment_id=pay.id, event="order.created", payload=res.raw, received_at=utcnow(),
                                signature_valid=True, processed=True))
    audit_service.log("payment_initiated", "PAYMENT", pay, remarks=f"{method} Rs {pay.amount}")
    sale_service.set_status(order, SaleStatus.PAYMENT_PENDING, buyer_user, f"Payment {txn_no} initiated")
    return pay


def simulate_gateway_callback(pay, succeed=None, reason=None):
    """Simulator only: produce the signed webhook a real gateway would POST, then process it."""
    gw = gateway()
    if succeed is None:
        succeed = not getattr(gw, "should_fail", lambda: False)()
    payload, sig = gw.build_webhook(pay.gateway_order_id, pay.txn_no, pay.amount, succeed, reason)
    return handle_webhook(payload, sig)


def handle_webhook(payload: dict, signature: str):
    """Entry point for gateway callbacks (/payments/webhook). Signature-verified and idempotent."""
    gw = gateway()
    valid = gw.verify_webhook(payload, signature)
    pay = Payment.query.filter_by(gateway_order_id=payload.get("gateway_order_id")).first()
    ev = PaymentEvent(payment_id=pay.id if pay else None, event=payload.get("event", "unknown"), payload=payload,
                      signature=signature, signature_valid=valid, received_at=utcnow())
    db.session.add(ev)
    if not valid:
        audit_service.log("payment_webhook_rejected", "SECURITY", entity_type="Payment",
                          entity_id=pay.id if pay else None, result="DENIED", remarks="invalid signature")
        raise ValidationError("Invalid webhook signature")
    if pay is None:
        raise ValidationError("Unknown payment reference")
    if pay.status in ("SUCCESS", "FAILED", "REFUNDED"):
        ev.processed = True
        return pay  # idempotent re-delivery
    if payload.get("txn_no") != pay.txn_no:
        raise ValidationError("Webhook transaction mismatch")
    if payload["event"] == "payment.captured":
        _on_success(pay, payload)
    else:
        _on_failure(pay, payload.get("reason") or "Declined")
    ev.processed = True
    return pay


def _on_success(pay, payload):
    from app.services import buyer_service, sale_service

    order = pay.order
    pay.amount = money(payload.get("amount", pay.amount))
    pay.status = "SUCCESS"
    pay.gateway_ref = payload.get("utr")
    pay.paid_at = utcnow()
    suspicious = fraud_service.on_payment(pay, order.buyer_payable)
    gw = gateway()
    res = log_call("payment", "hold_in_escrow", gw.name, lambda: gw.hold_in_escrow(pay.gateway_ref, pay.amount),
                   pay.txn_no)
    pay.escrow_status = "HELD" if res.ok else "NONE"
    buyer_service.unblock_amount(order.buyer, order.buyer_payable, order.order_no, None)
    ledger_service.anchor("PAYMENT_CONFIRMED", "payment", pay.txn_no,
                          {"txn_no": pay.txn_no, "order": order.order_no, "amount": str(pay.amount),
                           "utr_hash": __import__("hashlib").sha256((pay.gateway_ref or "").encode()).hexdigest()})
    audit_service.log("payment_success", "PAYMENT", pay, remarks=f"UTR {pay.gateway_ref}")
    if suspicious:
        sale_service.set_status(order, SaleStatus.DISPUTED, None, "Payment amount mismatch - under review")
        return
    sale_service.set_status(order, SaleStatus.PAYMENT_AUTHORIZED, None, f"Payment {pay.txn_no} held in escrow")
    sale_service.issue_invoices(order)
    lifecycle.transition(order.seal, SealStatus.PAYMENT_AUTHORIZED, None, note=f"Payment {pay.txn_no}",
                         context={"order": order, "payment": pay}, system=True)
    users = [u for u in (order.buyer.user, order.farmer.user) if u]
    notification_service.notify(users, "payment.success", {"txn_no": pay.txn_no, "amount": f"{pay.amount:,.2f}",
                                                           "order_no": order.order_no}, link=f"/orders/{order.id}")


def _on_failure(pay, reason):
    pay.status = "FAILED"
    pay.failure_reason = reason
    audit_service.log("payment_failed", "PAYMENT", pay, result="FAILURE", remarks=reason)
    fraud_service.on_payment(pay, pay.order.buyer_payable)
    if pay.order.buyer.user:
        notification_service.notify(pay.order.buyer.user, "payment.failed", {
            "txn_no": pay.txn_no, "order_no": pay.order.order_no, "reason": reason}, link=f"/orders/{pay.order_id}")


# ------------------------------------------------------------------ settlement
def _beneficiary_account(owner_type, owner_id):
    return (BankAccount.query.filter_by(owner_type=owner_type, owner_id=owner_id, is_primary=True, verified=True).first()
            or BankAccount.query.filter_by(owner_type=owner_type, owner_id=owner_id, verified=True).first())


def build_settlements(order, actor=None):
    """Create settlement lines once delivery is verified (conditional settlement)."""
    if order.settlements.count():
        return order.settlements.all()
    pay = order.payment
    if not pay or pay.status != "SUCCESS" or pay.escrow_status != "HELD":
        raise ValidationError("No escrowed payment to settle")
    sh = order.shipment
    rows = []
    lines = [
        ("FARMER", order.farmer_id, order.farmer.full_name, order.gross_amount,
         money(order.handling_charges + order.weighing_charges + order.other_deductions), order.farmer_net,
         {"gross": str(order.gross_amount), "handling": str(order.handling_charges),
          "weighing": str(order.weighing_charges), "other": str(order.other_deductions)}),
        ("APMC", order.apmc_id, order.apmc.name,
         money(order.market_fee + order.statutory_charges + order.gst_on_fee + order.handling_charges + order.weighing_charges),
         money(0), money(order.market_fee + order.statutory_charges + order.gst_on_fee + order.handling_charges +
                         order.weighing_charges),
         {"market_fee": str(order.market_fee), "cess": str(order.statutory_charges), "gst": str(order.gst_on_fee),
          "handling": str(order.handling_charges), "weighing": str(order.weighing_charges)}),
    ]
    if sh and float(order.transport_charges) > 0:
        lines.append(("TRANSPORTER", sh.transporter_id, sh.transporter.name, order.transport_charges, money(0),
                      order.transport_charges, {"transport": str(order.transport_charges), "shipment": sh.shipment_no}))
    total_net = sum(float(x[5]) for x in lines)
    if abs(total_net - float(pay.amount)) > 0.05 + float(order.other_deductions):
        # other deductions are retained in escrow (e.g. commission) - anything else is a reconciliation error
        raise ValidationError(f"Settlement total {total_net:.2f} does not reconcile with escrow {pay.amount}")
    for btype, bid, name, gross, ded, net, breakdown in lines:
        acct = _beneficiary_account(btype.lower(), bid)
        s = Settlement(settlement_no=next_id("settlement", utcnow().strftime("%Y%m")), order_id=order.id,
                       payment_id=pay.id, beneficiary_type=btype, beneficiary_id=bid, beneficiary_name=name,
                       bank_account_id=acct.id if acct else None, gross_amount=gross, deductions=ded, net_amount=net,
                       breakdown=breakdown, status="PENDING" if acct else "ON_HOLD",
                       hold_reason=None if acct else "No verified bank account on record")
        db.session.add(s)
        rows.append(s)
    db.session.flush()
    audit_service.log("settlements_created", "PAYMENT", order, remarks=f"{len(rows)} lines")
    return rows


def hold_settlements(order, reason):
    for s in order.settlements.filter(Settlement.status.in_(["PENDING", "FAILED"])):
        s.status, s.hold_reason = "ON_HOLD", reason
    if order.farmer.user:
        notification_service.notify(order.farmer.user, "settlement.hold", {"order_no": order.order_no, "reason": reason})


def release_hold(order, actor, note):
    if not actor.can("payment.manage"):
        raise PermissionDenied("Not authorised")
    n = 0
    for s in order.settlements.filter_by(status="ON_HOLD"):
        acct = _beneficiary_account(s.beneficiary_type.lower(), s.beneficiary_id)
        if not acct:
            continue
        s.bank_account_id, s.status, s.hold_reason = acct.id, "PENDING", None
        n += 1
    audit_service.log("settlement_hold_released", "APPROVAL", order, remarks=note)
    return n


def pay_settlement(s, actor=None):
    if s.status not in ("PENDING", "FAILED"):
        raise ValidationError(f"Settlement is {s.status}")
    acct = db.session.get(BankAccount, s.bank_account_id) if s.bank_account_id else None
    if acct is None:
        s.status, s.hold_reason = "ON_HOLD", "No verified bank account"
        return s
    gw = gateway()
    s.status = "PROCESSING"
    s.attempts = (s.attempts or 0) + 1
    res = log_call("payment", "payout", gw.name, lambda: gw.payout(
        {"account_no": decrypt_field(acct.account_no_enc), "ifsc": acct.ifsc, "name": acct.holder_name},
        s.net_amount, f"{s.order.order_no} {s.beneficiary_type}"), s.settlement_no)
    if res.ok:
        s.status, s.payout_ref, s.paid_at, s.failure_reason = "PAID", res.reference, utcnow(), None
        s.approved_by_id = getattr(actor, "id", None)
        ledger_service.anchor("SETTLEMENT", "settlement", s.settlement_no,
                              {"settlement": s.settlement_no, "order": s.order.order_no, "type": s.beneficiary_type,
                               "net": str(s.net_amount), "ref": res.reference})
        audit_service.log("settlement_paid", "PAYMENT", s, remarks=f"{s.beneficiary_type} Rs {s.net_amount}", user=actor)
        if s.beneficiary_type == "FARMER" and s.order.farmer.user:
            notification_service.notify(s.order.farmer.user, "settlement.paid", {
                "amount": f"{s.net_amount:,.2f}", "account": acct.account_masked, "order_no": s.order.order_no,
                "ref": res.reference}, link=f"/orders/{s.order_id}")
    else:
        s.status, s.failure_reason = "FAILED", res.message
        audit_service.log("settlement_failed", "PAYMENT", s, result="FAILURE", remarks=res.message, user=actor)
    return s


def settle_order(order, actor=None):
    """Release escrow and pay all settlement lines; completes the seal lifecycle when all are paid."""
    from app.services import sale_service

    if order.status != SaleStatus.DELIVERED:
        raise ValidationError("Settlement is released only after verified delivery")
    d = order.shipment.delivery if order.shipment else None
    if not d or d.status not in ("VERIFIED", "CLOSED"):
        raise ValidationError("Delivery has an open discrepancy - settlement on hold")
    rows = build_settlements(order, actor)
    for s in rows:
        if s.status in ("PENDING", "FAILED"):
            pay_settlement(s, actor)
    if all(s.status == "PAID" for s in order.settlements):
        pay = order.payment
        gw = gateway()
        log_call("payment", "release_escrow", gw.name, lambda: gw.release_escrow(pay.gateway_ref, pay.amount), pay.txn_no)
        pay.escrow_status, pay.released_at = "RELEASED", utcnow()
        order.settled_at = utcnow()
        sale_service.set_status(order, SaleStatus.SETTLED, actor, "All settlements paid")
        lifecycle.transition(order.seal, SealStatus.COMPLETED, actor, note="Farmer settlement completed",
                             context={"order": order}, system=True)
        if d.status == "VERIFIED":
            d.status = "CLOSED"
        sh = order.shipment
        if sh.status == "DELIVERED":
            sh.status, sh.closed_at = "CLOSED", utcnow()
    return order


def refund(pay, amount, reason, actor):
    from app.services import sale_service

    amount = money(amount)
    if pay.status != "SUCCESS" or pay.escrow_status not in ("HELD", "PARTIAL"):
        raise ValidationError("Only escrowed payments can be refunded")
    already = sum(float(r.amount) for r in pay.refunds.filter(Refund.status == "PROCESSED"))
    if amount <= 0 or float(amount) + already > float(pay.amount) + 0.001:
        raise ValidationError("Refund amount exceeds the refundable balance")
    gw = gateway()
    r = Refund(refund_no=next_id("refund", utcnow().strftime("%Y%m")), payment_id=pay.id, amount=amount, reason=reason,
               requested_by_id=getattr(actor, "id", None))
    db.session.add(r)
    res = log_call("payment", "refund", gw.name, lambda: gw.refund(pay.gateway_ref, amount, reason), r.refund_no)
    if res.ok:
        r.status, r.gateway_ref, r.processed_at = "PROCESSED", res.reference, utcnow()
        full = abs(float(amount) + already - float(pay.amount)) < 0.01
        pay.escrow_status = "REFUNDED" if full else "PARTIAL"
        if full:
            pay.status = "REFUNDED"
    else:
        r.status = "FAILED"
    audit_service.log("refund", "PAYMENT", r, remarks=reason, user=actor)
    if pay.order.status == SaleStatus.DISPUTED and pay.status == "REFUNDED":
        sale_service.set_status(pay.order, SaleStatus.CANCELLED, actor, "Refunded")
    return r


def reconcile(actor=None):
    """Match every successful payment against gateway status; flag mismatches."""
    gw = gateway()
    checked = matched = mismatched = 0
    details = []
    for pay in Payment.query.filter(Payment.status.in_(["SUCCESS", "PENDING"]), Payment.reconciled.is_(False)).all():
        checked += 1
        st = log_call("payment", "fetch_status", gw.name, lambda p=pay: gw.fetch_status(p.gateway_order_id), pay.txn_no)
        ok = (st.status == pay.status) or (st.status == "UNKNOWN" and pay.status == "SUCCESS" and pay.gateway_ref)
        events_ok = pay.events.filter_by(signature_valid=True, event="payment.captured").count() > 0 \
            if pay.status == "SUCCESS" else True
        if ok and events_ok:
            matched += 1
            if pay.status == "SUCCESS":
                pay.reconciled, pay.reconciled_at = True, utcnow()
        else:
            mismatched += 1
            details.append({"txn_no": pay.txn_no, "system": pay.status, "gateway": st.status,
                            "signed_capture_event": events_ok})
    run = ReconciliationRun(run_at=utcnow(), run_by_id=getattr(actor, "id", None), checked=checked, matched=matched,
                            mismatched=mismatched, details=details)
    db.session.add(run)
    audit_service.log("payment_reconciliation", "PAYMENT", run, remarks=f"{matched}/{checked} matched", user=actor)
    return run


def retry_failed_settlements(actor=None):
    n = 0
    for s in Settlement.query.filter(Settlement.status == "FAILED", Settlement.attempts < 3).all():
        pay_settlement(s, actor)
        n += 1
    return n

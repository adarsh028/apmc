"""Auctions, sale orders, payments, escrow, settlement, refunds, reconciliation."""
from datetime import timedelta
from decimal import Decimal

import pytest

from app.services.errors import PermissionDenied, ValidationError


def test_bid_rules_min_increment_and_highest(flow):
    from app.services import auction_service

    a = flow.auction(opening=4800, reserve=4900)
    with pytest.raises(ValidationError):
        auction_service.place_bid(a, flow.buyer, 4700, flow.buyer_user)  # below opening
    auction_service.place_bid(a, flow.buyer, 4800, flow.buyer_user)
    with pytest.raises(ValidationError):
        auction_service.place_bid(a, flow.buyer2_user.party, 4805, flow.buyer2_user)  # < +10 increment
    with pytest.raises(ValidationError):
        auction_service.place_bid(a, flow.buyer, 4900, flow.buyer_user)  # already highest
    b2 = auction_service.place_bid(a, flow.buyer2_user.party, 4810, flow.buyer2_user)
    assert a.highest_bid.id == b2.id and a.current_price == Decimal("4810.00")
    snap = auction_service.snapshot(a, flow.buyer)
    assert "reserve_price" not in snap and snap["min_next_bid"] == 4820.0 and not snap["leading"]


def test_seller_cannot_bid_and_ineligible_buyers(flow, db):
    from app.services import auction_service

    a = flow.auction()
    with pytest.raises((PermissionDenied, ValidationError)):
        auction_service.place_bid(a, flow.buyer, 5000, flow.farmer_user)
    b = flow.buyer
    b.security_deposit = 0
    db.session.flush()
    with pytest.raises(ValidationError, match="deposit"):
        auction_service.place_bid(a, b, 5000, flow.buyer_user)
    b.security_deposit = 500000
    b.licence_valid_to = a.start_at.date() - timedelta(days=1)
    db.session.flush()
    with pytest.raises(ValidationError, match="licence"):
        auction_service.place_bid(a, b, 5000, flow.buyer_user)


def test_reserve_not_met_no_sale(flow):
    from app.services import auction_service

    a = flow.auction(opening=4800, reserve=5500)
    auction_service.place_bid(a, flow.buyer, 4900, flow.buyer_user)
    flow.end(a)
    assert a.status == "NO_SALE" and a.seal.status == "ACTIVE"


def test_no_bids_no_sale_and_reopen(flow):
    from app.services import auction_service
    from app.utils.helpers import utcnow

    a = flow.end(flow.auction())
    assert a.status == "NO_SALE"
    new = auction_service.reopen(a, flow.officer, utcnow(), utcnow() + timedelta(hours=1))
    assert new.reopened_from_id == a.id and new.seal.status == "LISTED"


def test_anti_sniping_extension(flow, db):
    from app.services import auction_service
    from app.utils.helpers import utcnow

    a = flow.auction()
    a.end_at = utcnow() + timedelta(seconds=20)
    db.session.flush()
    auction_service.place_bid(a, flow.buyer, 4800, flow.buyer_user)
    assert a.extensions_count == 1 and (a.end_at - utcnow()).total_seconds() > 50


def test_proxy_bidding(flow):
    from app.services import auction_service

    a = flow.auction(opening=4800, reserve=4900)
    b1, b2 = flow.buyer, flow.buyer2_user.party
    auction_service.set_proxy(a, b1, 5200, flow.buyer_user)
    assert a.highest_bid.buyer_id == b1.id and a.highest_bid.is_proxy
    auction_service.place_bid(a, b2, 5000, flow.buyer2_user)
    hb = a.highest_bid
    assert hb.buyer_id == b1.id and hb.amount == Decimal("5010.00") and hb.is_proxy
    auction_service.place_bid(a, b2, 5300, flow.buyer2_user)  # beats proxy maximum
    assert a.highest_bid.buyer_id == b2.id


def test_farmer_reject_returns_seal_active(flow):
    from app.services import auction_service

    a = flow.auction()
    auction_service.place_bid(a, flow.buyer, 4950, flow.buyer_user)
    flow.end(a)
    assert a.status == "AWAITING_FARMER" and a.seal.status == "AUCTIONED"
    with pytest.raises(PermissionDenied):
        auction_service.farmer_decide(a, flow.buyer_user, True)
    auction_service.farmer_decide(a, flow.farmer_user, False, "Price too low")
    assert a.status == "NO_SALE" and a.seal.status == "ACTIVE"


def test_apmc_rejects_result(flow):
    from app.services import auction_service

    a = flow.auction()
    auction_service.place_bid(a, flow.buyer, 4950, flow.buyer_user)
    flow.end(a)
    auction_service.farmer_decide(a, flow.farmer_user, True)
    with pytest.raises(ValidationError):
        auction_service.apmc_decide(a, flow.officer, False)  # reason required
    auction_service.apmc_decide(a, flow.officer, False, "Collusion suspected")
    assert a.status == "REJECTED" and a.seal.status == "ACTIVE"


def test_farmer_deadline_expiry(flow, db):
    from app.services import auction_service
    from app.utils.helpers import utcnow

    a = flow.auction()
    auction_service.place_bid(a, flow.buyer, 4950, flow.buyer_user)
    flow.end(a)
    a.farmer_deadline = utcnow() - timedelta(minutes=1)
    db.session.flush()
    auction_service.refresh_status(a)
    assert a.status == "NO_SALE" and a.farmer_decision == "REJECTED"


def test_sale_order_fees_contract_and_buyer_block(flow):
    order = flow.sold(price=5000)
    snap = order.fee_snapshot
    assert order.status == "PAYMENT_PENDING" and order.seal.status == "SOLD"
    assert order.gross_amount == Decimal(str(order.quantity)) * 5000
    assert order.buyer_payable == order.gross_amount + order.market_fee + order.statutory_charges + \
        order.gst_on_fee + order.transport_charges
    assert order.farmer_net == order.gross_amount - order.handling_charges - order.weighing_charges - \
        order.other_deductions
    assert snap["market_fee_pct"] == "1.050" or Decimal(snap["market_fee_pct"]) == Decimal("1.05")
    assert order.contract_hash and order.contract_signature
    assert float(order.buyer.blocked_amount) >= float(order.buyer_payable)


def test_payment_webhook_signature_and_idempotency(flow):
    from app.models import PaymentEvent
    from app.services import payment_service

    order = flow.sold()
    pay = payment_service.initiate(order, flow.buyer_user, "NEFT")
    assert payment_service.initiate(order, flow.buyer_user, "NEFT").id == pay.id  # pending reused
    gw = payment_service.gateway()
    payload, sig = gw.build_webhook(pay.gateway_order_id, pay.txn_no, pay.amount, True)
    with pytest.raises(ValidationError):
        payment_service.handle_webhook(payload, "0" * 64)
    assert pay.status == "PENDING"
    assert PaymentEvent.query.filter_by(payment_id=pay.id, signature_valid=False).count() == 1
    payment_service.handle_webhook(payload, sig)
    assert pay.status == "SUCCESS" and pay.escrow_status == "HELD" and order.status == "PAYMENT_AUTHORIZED"
    assert order.seal.status == "PAYMENT_AUTHORIZED" and order.invoices.count() == 3
    payment_service.handle_webhook(payload, sig)  # re-delivery is a no-op
    assert pay.status == "SUCCESS" and order.invoices.count() == 3


def test_payment_failure_and_retry(flow):
    from app.services import payment_service

    order = flow.sold()
    pay = payment_service.initiate(order, flow.buyer_user, "UPI", "buyer@upi")
    payment_service.simulate_gateway_callback(pay, succeed=False, reason="Insufficient funds")
    assert pay.status == "FAILED" and order.status == "PAYMENT_PENDING"
    pay2 = payment_service.initiate(order, flow.buyer_user, "NEFT")
    assert pay2.id != pay.id and pay2.attempts == 2
    with pytest.raises(PermissionDenied):
        payment_service.initiate(order, flow.farmer_user, "NEFT")


def test_rtgs_minimum(flow):
    from app.services import payment_service

    order = flow.sold()
    if float(order.buyer_payable) < 200000:
        with pytest.raises(ValidationError, match="RTGS"):
            payment_service.initiate(order, flow.buyer_user, "RTGS")


def test_settlement_split_sums_to_escrow(flow):
    sh = flow.delivered()
    order = sh.order
    assert order.status == "SETTLED" and order.seal.status == "COMPLETED"
    total = sum(float(s.net_amount) for s in order.settlements)
    assert abs(total + float(order.other_deductions) - float(order.payment.amount)) < 0.01
    kinds = {s.beneficiary_type for s in order.settlements}
    assert {"FARMER", "APMC"} <= kinds
    assert all(s.status == "PAID" and s.payout_ref for s in order.settlements)
    assert order.payment.escrow_status == "RELEASED"
    farmer = next(s for s in order.settlements if s.beneficiary_type == "FARMER")
    assert farmer.net_amount == order.farmer_net


def test_cancel_paid_order_refunds_and_relists(flow):
    from app.services import sale_service

    order = flow.paid()
    sale_service.cancel(order, flow.officer, "Buyer withdrew")
    pay = order.payment
    assert order.status == "CANCELLED" and pay.status == "REFUNDED" and pay.escrow_status == "REFUNDED"
    assert order.seal.status == "ACTIVE"


def test_partial_refund_limits(flow):
    from app.services import payment_service

    order = flow.paid()
    pay = order.payment
    r = payment_service.refund(pay, 100, "Goodwill", flow.officer)
    assert r.status == "PROCESSED" and pay.escrow_status == "PARTIAL"
    with pytest.raises(ValidationError):
        payment_service.refund(pay, float(pay.amount), "Too much", flow.officer)


def test_reconciliation(flow, db):
    from app.services import payment_service

    flow.paid()
    run = payment_service.reconcile(flow.officer)
    assert run.checked >= 1 and run.mismatched == 0


def test_amendment_quantity(flow):
    from app.services import sale_service

    order = flow.sold()
    with pytest.raises(ValidationError):
        sale_service.request_amendment(order, flow.buyer_user, "quantity", 9999, "more")
    am = sale_service.request_amendment(order, flow.buyer_user, "quantity", 10, "Partial lift")
    old_hash = order.contract_hash
    sale_service.decide_amendment(am, flow.officer, True, "ok")
    assert float(order.quantity) == 10 and order.contract_hash != old_hash
    assert order.gross_amount == Decimal("10") * order.unit_price

"""Module 12 (UI) - buyer payments via (simulated) gateway, signed webhooks, escrow, settlements,
refunds, reconciliation, buyer deposit ledger."""
from flask import Blueprint, abort, jsonify, make_response, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func

from app.extensions import csrf, db
from app.models.buyer import BuyerLedgerEntry
from app.models.payment import Payment, PaymentEvent, ReconciliationRun, Refund, Settlement
from app.models.sale import SaleOrder
from app.services import payment_service
from app.services.errors import ServiceError, ValidationError
from app.utils.helpers import paginate
from app.utils.permissions import Role, permission_required
from app.utils.web import get_or_404, run

bp = Blueprint("payments", __name__, url_prefix="/payments")


def _scoped_payments():
    u = current_user
    q = Payment.query.join(SaleOrder, SaleOrder.id == Payment.order_id)
    if u.role == Role.BUYER:
        return q.filter(Payment.buyer_id == (u.party.id if u.party else -1))
    if u.role == Role.FARMER:
        return q.filter(SaleOrder.farmer_id == (u.party.id if u.party else -1))
    if u.role in Role.STAFF:
        if u.role not in (Role.ADMIN, Role.AUDITOR) and u.apmc_id:
            q = q.filter(SaleOrder.apmc_id == u.apmc_id)
        return q
    abort(403)


def _payment_or_404(payment_id):
    p = get_or_404(Payment, payment_id)
    if not _scoped_payments().filter(Payment.id == p.id).first():
        abort(403)
    return p


@bp.get("/")
@login_required
def index():
    u = current_user
    tab = request.args.get("tab", "payments")
    ctx = {"tab": tab}
    pay_q = _scoped_payments()
    if request.args.get("status") and tab == "payments":
        pay_q = pay_q.filter(Payment.status == request.args["status"])
    ctx["payments"] = paginate(pay_q, search_fields=[Payment.txn_no, Payment.gateway_ref, SaleOrder.order_no],
                               sort_fields={"created": Payment.created_at, "amount": Payment.amount},
                               default_sort=Payment.id.desc()) if tab == "payments" else None
    set_q = Settlement.query.join(SaleOrder, SaleOrder.id == Settlement.order_id)
    if u.role == Role.FARMER:
        set_q = set_q.filter(SaleOrder.farmer_id == (u.party.id if u.party else -1), Settlement.beneficiary_type == "FARMER")
    elif u.role == Role.BUYER:
        set_q = set_q.filter(db.false())
    elif u.role not in (Role.ADMIN, Role.AUDITOR) and u.apmc_id:
        set_q = set_q.filter(SaleOrder.apmc_id == u.apmc_id)
    if tab == "settlements":
        if request.args.get("status"):
            set_q = set_q.filter(Settlement.status == request.args["status"])
        ctx["settlements"] = paginate(set_q, search_fields=[Settlement.settlement_no, Settlement.beneficiary_name,
                                                            SaleOrder.order_no], default_sort=Settlement.id.desc())
    if tab == "refunds" and u.role in Role.STAFF:
        ctx["refunds"] = Refund.query.order_by(Refund.id.desc()).limit(100).all()
    if tab == "reconciliation" and u.role in Role.STAFF:
        ctx["runs"] = ReconciliationRun.query.order_by(ReconciliationRun.id.desc()).limit(30).all()
        ctx["events"] = PaymentEvent.query.order_by(PaymentEvent.id.desc()).limit(30).all()
    if tab == "deposits" and u.role == Role.BUYER and u.party:
        ctx["ledger"] = BuyerLedgerEntry.query.filter_by(buyer_id=u.party.id).order_by(BuyerLedgerEntry.id.desc()).limit(200).all()
        ctx["buyer"] = u.party
    if u.role in Role.STAFF:
        ctx["summary"] = {
            "escrow": float(db.session.query(func.coalesce(func.sum(Payment.amount), 0)).filter(Payment.escrow_status == "HELD").scalar() or 0),
            "pending": Payment.query.filter(Payment.status.in_(["PENDING", "INITIATED"])).count(),
            "failed": Payment.query.filter_by(status="FAILED").count(),
            "held": Settlement.query.filter(Settlement.status.in_(["ON_HOLD", "FAILED"])).count(),
            "paid_out": float(db.session.query(func.coalesce(func.sum(Settlement.net_amount), 0)).filter(Settlement.status == "PAID").scalar() or 0),
            "unreconciled": Payment.query.filter(Payment.status == "SUCCESS", Payment.reconciled.is_(False)).count(),
        }
    if u.role == Role.FARMER and u.party:
        ctx["farmer_summary"] = {
            "received": float(set_q.filter(Settlement.status == "PAID").with_entities(func.coalesce(func.sum(Settlement.net_amount), 0)).scalar() or 0),
            "pending": float(set_q.filter(Settlement.status != "PAID").with_entities(func.coalesce(func.sum(Settlement.net_amount), 0)).scalar() or 0),
        }
    return render_template("payments/index.html", **ctx)


@bp.route("/pay/<int:order_id>", methods=["GET", "POST"])
@login_required
def pay(order_id):
    order = get_or_404(SaleOrder, order_id)
    if not (current_user.role == Role.BUYER and current_user.party and current_user.party.id == order.buyer_id) \
            and not current_user.can("payment.manage"):
        abort(403)
    if request.method == "POST":
        p, resp, err = run(lambda: payment_service.initiate(order, current_user, request.form.get("method"),
                                                            request.form.get("payer_vpa")))
        if err is not None:
            return resp
        return redirect(url_for("payments.gateway", payment_id=p.id))
    pending = Payment.query.filter(Payment.order_id == order.id, Payment.status.in_(["INITIATED", "PENDING"])).first()
    failed = Payment.query.filter_by(order_id=order.id, status="FAILED").all()
    return render_template("payments/pay.html", o=order, pending=pending, failed=failed)


@bp.route("/gateway/<int:payment_id>", methods=["GET", "POST"])
@login_required
def gateway(payment_id):
    """SIMULATED bank / payment-gateway page. A real gateway would host this page and POST the signed
    webhook to /payments/webhook; here the simulator builds the identical signed payload."""
    p = _payment_or_404(payment_id)
    if not (current_user.role == Role.BUYER or current_user.can("payment.manage")):
        abort(403)
    if request.method == "POST":
        if p.status not in ("PENDING", "INITIATED"):
            return redirect(url_for("orders.detail", order_id=p.order_id))
        succeed = request.form.get("decision") == "approve"
        _, resp, err = run(lambda: payment_service.simulate_gateway_callback(p, succeed, request.form.get("reason") or None),
                           "Payment successful — amount held in APMC escrow." if succeed else "Payment declined by bank.",
                           url_for("orders.detail", order_id=p.order_id))
        return resp
    ev = p.events.filter_by(event="order.created").first()
    instructions = (ev.payload or {}).get("instructions", {}) if ev else {}
    return render_template("payments/gateway.html", p=p, o=p.order, instructions=instructions)


@bp.post("/webhook")
@csrf.exempt
def webhook():
    """Gateway callback endpoint - verifies HMAC signature (X-Gateway-Signature) and processes idempotently."""
    payload = request.get_json(silent=True)
    sig = request.headers.get("X-Gateway-Signature", "")
    if not isinstance(payload, dict):
        return jsonify({"error": "invalid_payload"}), 400
    try:
        p = payment_service.handle_webhook(payload, sig)
        db.session.commit()
    except ServiceError as e:
        # persist the rejected event / audit record, then report
        db.session.commit()
        return jsonify({"error": e.code, "message": e.message}), e.status_code
    return jsonify({"ok": True, "txn_no": p.txn_no, "status": p.status, "escrow": p.escrow_status})


@bp.post("/<int:payment_id>/refund")
@login_required
@permission_required("payment.manage")
def refund(payment_id):
    p = _payment_or_404(payment_id)

    def go():
        amt = request.form.get("amount") or p.amount
        if not request.form.get("reason"):
            raise ValidationError("Refund reason is required")
        return payment_service.refund(p, amt, request.form.get("reason"), current_user)

    return run(go, lambda r: f"Refund {r.refund_no}: {r.status}.", request.referrer or url_for("payments.index"))[1]


@bp.get("/<int:payment_id>/receipt.pdf")
@login_required
def receipt_pdf(payment_id):
    from app.services import document_pdfs

    p = _payment_or_404(payment_id)
    resp = make_response(document_pdfs.payment_receipt_pdf(p, current_user))
    resp.headers["Content-Type"] = "application/pdf"
    resp.headers["Content-Disposition"] = f'inline; filename="RECEIPT_{p.txn_no}.pdf"'
    return resp


@bp.post("/reconcile")
@login_required
@permission_required("payment.manage")
def reconcile():
    return run(lambda: payment_service.reconcile(current_user),
               lambda r: f"Reconciliation: {r.matched}/{r.checked} matched, {r.mismatched} mismatched.",
               url_for("payments.index", tab="reconciliation"))[1]


@bp.post("/settlements/<int:settlement_id>/pay")
@login_required
@permission_required("payment.manage")
def pay_settlement(settlement_id):
    s = get_or_404(Settlement, settlement_id)

    def go():
        payment_service.pay_settlement(s, current_user)
        order = s.order
        if order.status == "DELIVERED" and all(x.status == "PAID" for x in order.settlements):
            payment_service.settle_order(order, current_user)
        return s

    return run(go, lambda r: f"Settlement {r.settlement_no}: {r.status}.", request.referrer or url_for("payments.index", tab="settlements"))[1]


@bp.post("/orders/<int:order_id>/release")
@login_required
@permission_required("payment.manage")
def release_hold(order_id):
    order = get_or_404(SaleOrder, order_id)
    return run(lambda: payment_service.release_hold(order, current_user, request.form.get("note") or "Released"),
               lambda n: f"{n} settlement(s) released from hold.", request.referrer or url_for("payments.index", tab="settlements"))[1]


@bp.post("/orders/<int:order_id>/settle")
@login_required
@permission_required("payment.manage")
def settle(order_id):
    order = get_or_404(SaleOrder, order_id)
    return run(lambda: payment_service.settle_order(order, current_user), "Settlement processed.",
               url_for("orders.detail", order_id=order.id))[1]

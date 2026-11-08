"""Module 4 (UI) - Buyer / trader management (APMC staff)."""
from flask import Blueprint, abort, flash, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Auction, Bid, Buyer, BuyerLedgerEntry, SaleOrder
from app.models.kyc import KycIdType
from app.services import audit_service, kyc_service, party_service
from app.utils.helpers import paginate
from app.utils.permissions import Role, permission_required
from app.utils.web import apmc_scope, form_data, get_or_404, run

bp = Blueprint("buyers", __name__, url_prefix="/buyers")
STATUSES = ["PENDING", "APPROVED", "SUSPENDED", "BLACKLISTED", "REJECTED"]
TYPES = ["INDIVIDUAL", "TRADER", "PROCESSOR", "WHOLESALER", "EXPORTER", "RETAILER"]


def _can_view():
    if not (current_user.can("buyer.manage") or current_user.can("payment.manage") or
            current_user.role in (Role.AUDITOR, Role.ADMIN)):
        abort(403)


def _buyer(buyer_id):
    b = get_or_404(Buyer, buyer_id)
    if current_user.role != Role.ADMIN and current_user.apmc_id and b.apmc_id != current_user.apmc_id:
        abort(403)
    return b


@bp.get("/")
@login_required
def index():
    _can_view()
    q = apmc_scope(Buyer.query, Buyer.apmc_id)
    if request.args.get("status"):
        q = q.filter(Buyer.status == request.args["status"])
    if request.args.get("buyer_type"):
        q = q.filter(Buyer.buyer_type == request.args["buyer_type"])
    if request.args.get("licence") == "expired":
        from datetime import date

        q = q.filter((Buyer.licence_valid_to.is_(None)) | (Buyer.licence_valid_to < date.today()))
    page = paginate(q, [Buyer.business_name, Buyer.buyer_code, Buyer.contact_name, Buyer.licence_no, Buyer.gstin,
                        Buyer.mobile],
                    {"code": Buyer.buyer_code, "name": Buyer.business_name, "status": Buyer.status,
                     "licence": Buyer.licence_valid_to, "deposit": Buyer.security_deposit}, Buyer.id.desc())
    counts = dict(apmc_scope(db.session.query(Buyer.status, db.func.count(Buyer.id)), Buyer.apmc_id)
                  .group_by(Buyer.status).all())
    return render_template("buyers/index.html", page=page, counts=counts, statuses=STATUSES, types=TYPES)


@bp.get("/<int:buyer_id>")
@login_required
def detail(buyer_id):
    _can_view()
    b = _buyer(buyer_id)
    audit_service.log("buyer_viewed", "DATA_ACCESS", b)
    db.session.commit()
    tab = request.args.get("tab", "profile")
    ledger = b.ledger.order_by(BuyerLedgerEntry.id.desc()).limit(100).all()
    orders = SaleOrder.query.filter_by(buyer_id=b.id).order_by(SaleOrder.id.desc()).limit(50).all()
    bids = (Bid.query.filter_by(buyer_id=b.id).join(Auction, Bid.auction_id == Auction.id)
            .order_by(Bid.id.desc()).limit(50).all())
    stats = {
        "orders": SaleOrder.query.filter(SaleOrder.buyer_id == b.id, SaleOrder.status != "CANCELLED").count(),
        "value": float(db.session.query(db.func.coalesce(db.func.sum(SaleOrder.gross_amount), 0))
                       .filter(SaleOrder.buyer_id == b.id, SaleOrder.status != "CANCELLED").scalar() or 0),
        "bids": Bid.query.filter_by(buyer_id=b.id).count(),
        "won": Bid.query.filter_by(buyer_id=b.id, status="WON").count(),
        "cancelled": SaleOrder.query.filter_by(buyer_id=b.id, status="CANCELLED").count(),
    }
    return render_template("buyers/detail.html", b=b, tab=tab, ledger=ledger, orders=orders, bids=bids, stats=stats,
                           kyc=kyc_service.history(b), banks=party_service.bank_accounts("buyer", b.id),
                           KycIdType=KycIdType, id_types=kyc_service.ALLOWED["buyer"])


@bp.post("/<int:buyer_id>/status")
@login_required
@permission_required("buyer.manage")
def set_status(buyer_id):
    b = _buyer(buyer_id)
    status = request.form.get("status")
    _, resp, _ = run(lambda: party_service.set_party_status(b, status, current_user, request.form.get("reason")),
                     f"Buyer status set to {status}.", url_for("buyers.detail", buyer_id=b.id))
    return resp


@bp.post("/<int:buyer_id>/deposit")
@login_required
@permission_required("payment.manage", "buyer.manage")
def deposit(buyer_id):
    b = _buyer(buyer_id)
    data = form_data(decimals=("amount",))
    action = request.form.get("action", "deposit")
    fn = party_service.record_deposit if action == "deposit" else party_service.withdraw_deposit
    _, resp, _ = run(lambda: fn(b, data.get("amount") or 0, data.get("reference") or "-", current_user),
                     "Deposit ledger updated.", url_for("buyers.detail", buyer_id=b.id, tab="ledger"))
    return resp


@bp.post("/<int:buyer_id>/credit")
@login_required
@permission_required("buyer.manage")
def credit(buyer_id):
    b = _buyer(buyer_id)
    data = form_data(decimals=("credit_limit",))
    _, resp, _ = run(lambda: party_service.set_credit_limit(b, data.get("credit_limit") or 0, current_user,
                                                            data.get("note")),
                     "Credit limit updated.", url_for("buyers.detail", buyer_id=b.id, tab="ledger"))
    return resp


@bp.post("/<int:buyer_id>/licence")
@login_required
@permission_required("buyer.manage")
def licence(buyer_id):
    b = _buyer(buyer_id)
    data = form_data(dates=("licence_valid_from", "licence_valid_to"))

    def save():
        from app.services.errors import ValidationError

        if not data.get("licence_no") or not data.get("licence_valid_to"):
            raise ValidationError("Licence number and validity end date are required")
        if data.get("licence_valid_from") and data["licence_valid_to"] < data["licence_valid_from"]:
            raise ValidationError("Validity end must be after start")
        old = {"licence_no": b.licence_no, "to": str(b.licence_valid_to)}
        b.licence_no, b.licence_category = data["licence_no"], data.get("licence_category")
        b.licence_valid_from, b.licence_valid_to = data.get("licence_valid_from"), data["licence_valid_to"]
        audit_service.log("buyer_licence_updated", "APPROVAL", b, old=old,
                          new={"licence_no": b.licence_no, "to": str(b.licence_valid_to)})

    _, resp, _ = run(save, "Trader licence updated.", url_for("buyers.detail", buyer_id=b.id))
    return resp


@bp.post("/<int:buyer_id>/kyc")
@login_required
@permission_required("buyer.manage", "kyc.verify")
def verify_kyc(buyer_id):
    b = _buyer(buyer_id)
    kv, resp, _ = run(lambda: kyc_service.verify(b, request.form.get("id_type"), request.form.get("id_value"),
                                                 current_user, consent=bool(request.form.get("consent")),
                                                 method=request.form.get("method") or "ONLINE"),
                      redirect_to=url_for("buyers.detail", buyer_id=b.id, tab="kyc"))
    if kv is not None:
        flash(f"{KycIdType.LABELS[kv.id_type]} {kv.masked_value}: {kv.status}. {kv.remarks or ''}",
              "success" if kv.status == "VERIFIED" else "danger")
    return resp

"""Module 11 (UI) - sale orders, contracts, invoices, amendments, cancellation."""
from flask import Blueprint, abort, make_response, render_template, request, url_for
from flask_login import current_user, login_required

from app.models import Buyer, Farmer
from app.models.payment import Payment
from app.models.sale import Invoice, SaleAmendment, SaleOrder, SaleStatus
from app.services import sale_service
from app.utils.helpers import paginate
from app.utils.permissions import Role
from app.utils.web import get_or_404, run

bp = Blueprint("orders", __name__, url_prefix="/orders")


def _order_or_404(order_id):
    o = get_or_404(SaleOrder, order_id)
    if not sale_service.visible_orders_query(current_user).filter(SaleOrder.id == o.id).first():
        abort(403)
    return o


def _party_role(order):
    p = current_user.party
    if current_user.role == Role.FARMER and p and order.farmer_id == p.id:
        return "farmer"
    if current_user.role == Role.BUYER and p and order.buyer_id == p.id:
        return "buyer"
    return None


@bp.get("/")
@login_required
def index():
    if current_user.role in (Role.DRIVER,):
        abort(403)
    q = sale_service.visible_orders_query(current_user) \
        .join(Farmer, Farmer.id == SaleOrder.farmer_id).join(Buyer, Buyer.id == SaleOrder.buyer_id)
    if request.args.get("status"):
        q = q.filter(SaleOrder.status == request.args["status"])
    page = paginate(q, search_fields=[SaleOrder.order_no, Farmer.full_name, Buyer.business_name],
                    sort_fields={"order": SaleOrder.order_no, "created": SaleOrder.created_at,
                                 "amount": SaleOrder.gross_amount, "status": SaleOrder.status},
                    default_sort=SaleOrder.id.desc())
    return render_template("orders/index.html", page=page, statuses=SaleStatus.ALL)


@bp.get("/<int:order_id>")
@login_required
def detail(order_id):
    o = _order_or_404(order_id)
    return render_template("orders/detail.html", o=o, role=_party_role(o), pay=o.payment, sh=o.shipment,
                           invoices=o.invoices.all(), settlements=o.settlements.all(), history=o.history.all(),
                           amendments=o.amendments.order_by(SaleAmendment.id.desc()).all(),
                           payments=Payment.query.filter_by(order_id=o.id).order_by(Payment.id).all())


@bp.get("/<int:order_id>/contract.pdf")
@login_required
def contract_pdf(order_id):
    from app.services import document_pdfs

    o = _order_or_404(order_id)
    return _pdf(document_pdfs.contract_pdf(o, current_user), f"CONTRACT_{o.contract_no or o.order_no}.pdf")


@bp.get("/invoice/<int:invoice_id>.pdf")
@login_required
def invoice_pdf(invoice_id):
    from app.services import document_pdfs

    inv = get_or_404(Invoice, invoice_id)
    o = _order_or_404(inv.order_id)
    role = _party_role(o)
    if role and inv.party_type not in (role, "apmc") and not (role == "buyer" and inv.invoice_type == "FEE_RECEIPT"):
        abort(403)
    return _pdf(document_pdfs.invoice_pdf(inv, current_user), f"{inv.invoice_type}_{inv.invoice_no}.pdf")


def _pdf(data, name):
    resp = make_response(data)
    resp.headers["Content-Type"] = "application/pdf"
    resp.headers["Content-Disposition"] = f'inline; filename="{name}"'
    return resp


@bp.post("/<int:order_id>/amend")
@login_required
def amend(order_id):
    o = _order_or_404(order_id)
    if not (_party_role(o) or current_user.can("sale.manage")):
        abort(403)
    return run(lambda: sale_service.request_amendment(o, current_user, request.form.get("field"),
                                                      request.form.get("new_value"), request.form.get("reason")),
               "Amendment request submitted to APMC.", url_for("orders.detail", order_id=o.id))[1]


@bp.post("/amendments/<int:amendment_id>/decide")
@login_required
def decide_amendment(amendment_id):
    am = get_or_404(SaleAmendment, amendment_id)
    _order_or_404(am.order_id)
    approve = request.form.get("decision") == "approve"
    return run(lambda: sale_service.decide_amendment(am, current_user, approve, request.form.get("note")),
               "Amendment approved." if approve else "Amendment rejected.",
               url_for("orders.detail", order_id=am.order_id))[1]


@bp.post("/<int:order_id>/cancel")
@login_required
def cancel(order_id):
    o = _order_or_404(order_id)
    if not current_user.can("sale.manage"):
        abort(403)
    return run(lambda: sale_service.cancel(o, current_user, request.form.get("reason")), "Sale order cancelled.",
               url_for("orders.detail", order_id=o.id))[1]

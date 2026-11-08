"""Module 17 (UI) - AI-based fraud & anomaly review."""
import json

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func

from app.extensions import db
from app.models.governance import FraudAlert, RiskScore
from app.services import fraud_service
from app.utils.helpers import paginate
from app.utils.permissions import permission_required
from app.utils.web import get_or_404, run

bp = Blueprint("fraud", __name__, url_prefix="/fraud")


def _run(fn, success=None, redirect_to=None, error_redirect=None):
    """run() whose errors return to the same page (POST-only endpoints have no GET fallback)."""
    if error_redirect is None and isinstance(redirect_to, str):
        error_redirect = redirect_to
    return run(fn, success, redirect_to, error_redirect)

SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW"]
STATUSES = ["OPEN", "UNDER_REVIEW", "ESCALATED", "CONFIRMED", "DISMISSED"]


def entity_link(entity_type, entity_id, entity_ref):
    """(endpoint, kwargs) for the entity behind an alert."""
    from app.models.auction import Bid
    from app.models.seal import Seal

    if entity_type == "seal":
        s = db.session.get(Seal, entity_id)
        return ("seals.detail", {"seal_id": s.seal_id}) if s else (None, {})
    if entity_type == "shipment":
        return "shipments.detail", {"shipment_id": entity_id}
    if entity_type == "buyer":
        return "buyers.detail", {"buyer_id": entity_id}
    if entity_type == "auction":
        return "auctions.detail", {"auction_id": entity_id}
    if entity_type == "bid":
        b = db.session.get(Bid, entity_id)
        return ("auctions.detail", {"auction_id": b.auction_id}) if b else (None, {})
    if entity_type == "payment":
        from app.models.payment import Payment

        p = db.session.get(Payment, entity_id)
        return ("orders.detail", {"order_id": p.order_id}) if p else (None, {})
    if entity_type in ("driver", "vehicle"):
        return "transporters.index", {}
    if entity_type == "user":
        return "admin.index", {}
    return None, {}


def _entity_label(rs):
    from app.models import Buyer, Seal, Shipment, User

    m = {"seal": (Seal, "seal_id"), "buyer": (Buyer, "business_name"), "shipment": (Shipment, "shipment_no"),
         "user": (User, "username")}.get(rs.entity_type)
    if m:
        obj = db.session.get(m[0], rs.entity_id)
        if obj:
            return getattr(obj, m[1])
    return f"{rs.entity_type} #{rs.entity_id}"


@bp.get("/")
@login_required
@permission_required("fraud.review")
def index():
    q = FraudAlert.query
    if current_user.apmc_id and current_user.role != "admin":
        q = FraudAlert.query.filter((FraudAlert.apmc_id == current_user.apmc_id) | (FraudAlert.apmc_id.is_(None)))
    for f in ("status", "severity", "anomaly_type"):
        if request.args.get(f):
            q = q.filter(getattr(FraudAlert, f) == request.args[f])
    if request.args.get("open"):
        q = q.filter(FraudAlert.status.in_(["OPEN", "UNDER_REVIEW", "ESCALATED"]))
    page = paginate(q, search_fields=[FraudAlert.alert_no, FraudAlert.entity_ref, FraudAlert.description],
                    sort_fields={"risk": FraudAlert.risk_score, "created": FraudAlert.created_at,
                                 "type": FraudAlert.anomaly_type},
                    default_sort=FraudAlert.id.desc())
    by_type = db.session.query(FraudAlert.anomaly_type, func.count(FraudAlert.id),
                               func.sum(db.case((FraudAlert.status.in_(["OPEN", "UNDER_REVIEW", "ESCALATED"]), 1),
                                                else_=0))).group_by(FraudAlert.anomaly_type).all()
    by_status = dict(db.session.query(FraudAlert.status, func.count(FraudAlert.id)).group_by(FraudAlert.status).all())
    risky = RiskScore.query.filter(RiskScore.score > 0).order_by(RiskScore.score.desc()).limit(10).all()
    leaderboard = [{"rs": r, "label": _entity_label(r), "link": entity_link(r.entity_type, r.entity_id, None)}
                   for r in risky]
    model = fraud_service.model()
    return render_template("fraud/index.html", page=page, by_type=by_type, by_status=by_status, leaderboard=leaderboard,
                           types=fraud_service.ANOMALY_TYPES, severities=SEVERITIES, statuses=STATUSES,
                           model_version=model.MODEL_VERSION)


@bp.get("/alerts/<int:alert_id>")
@login_required
@permission_required("fraud.review")
def detail(alert_id):
    a = get_or_404(FraudAlert, alert_id)
    endpoint, kwargs = entity_link(a.entity_type, a.entity_id, a.entity_ref)
    related = FraudAlert.query.filter(FraudAlert.entity_type == a.entity_type, FraudAlert.entity_id == a.entity_id,
                                      FraudAlert.id != a.id).order_by(FraudAlert.id.desc()).limit(10).all()
    rs = RiskScore.query.filter_by(entity_type=a.entity_type, entity_id=a.entity_id).first()
    seal = buyer = None
    if a.entity_type == "seal":
        from app.models.seal import Seal

        seal = db.session.get(Seal, a.entity_id)
    elif a.entity_type == "shipment":
        from app.models.shipment import Shipment

        sh = db.session.get(Shipment, a.entity_id)
        seal = sh.seal if sh else None
    if a.entity_type == "buyer":
        from app.models.buyer import Buyer

        buyer = db.session.get(Buyer, a.entity_id)
    elif a.entity_type == "bid":
        from app.models.auction import Bid

        b = db.session.get(Bid, a.entity_id)
        buyer = b.buyer if b else None
    return render_template("fraud/detail.html", a=a, endpoint=endpoint, kwargs=kwargs,
                           evidence=json.dumps(a.evidence or {}, indent=2, default=str), related=related, rs=rs,
                           transitions=fraud_service.REVIEW_TRANSITIONS.get(a.status, []), seal=seal, buyer=buyer,
                           type_label=fraud_service.ANOMALY_TYPES.get(a.anomaly_type, a.anomaly_type))


@bp.post("/alerts/<int:alert_id>/review")
@login_required
@permission_required("fraud.review")
def review(alert_id):
    a = get_or_404(FraudAlert, alert_id)
    _, resp, _ = _run(lambda: fraud_service.review(a, request.form.get("status"), current_user,
                                                  request.form.get("notes"), request.form.get("action_taken")),
                     lambda x: f"Alert {x.alert_no} moved to {x.status}.", url_for("fraud.detail", alert_id=a.id))
    return resp


@bp.post("/alerts/<int:alert_id>/suspend-seal")
@login_required
@permission_required("seal.revoke")
def suspend_seal(alert_id):
    from app.models.seal import Seal, SealStatus
    from app.services import lifecycle

    a = get_or_404(FraudAlert, alert_id)
    seal = db.session.get(Seal, request.form.get("seal_id", type=int))
    if seal is None:
        flash("Seal not found", "danger")
        return redirect(url_for("fraud.detail", alert_id=a.id))

    def go():
        lifecycle.transition(seal, SealStatus.SUSPENDED, current_user, note=f"Fraud alert {a.alert_no}: "
                             f"{request.form.get('reason') or a.anomaly_type}")
        a.action_taken = f"Seal {seal.seal_id} suspended by {current_user.username}"
        if a.status == "OPEN":
            fraud_service.review(a, "UNDER_REVIEW", current_user, "Seal suspended pending investigation")

    _, resp, _ = _run(go, f"Seal {seal.seal_id} suspended.", url_for("fraud.detail", alert_id=a.id))
    return resp


@bp.post("/alerts/<int:alert_id>/suspend-buyer")
@login_required
@permission_required("buyer.manage")
def suspend_buyer(alert_id):
    from app.models.buyer import Buyer
    from app.services import party_service

    a = get_or_404(FraudAlert, alert_id)
    buyer = get_or_404(Buyer, request.form.get("buyer_id", type=int))

    def go():
        party_service.set_party_status(buyer, request.form.get("status") or "SUSPENDED", current_user,
                                       f"Fraud alert {a.alert_no}: {request.form.get('reason') or a.anomaly_type}")
        a.action_taken = f"Buyer {buyer.buyer_code} {buyer.status.lower()} by {current_user.username}"
        if a.status == "OPEN":
            fraud_service.review(a, "UNDER_REVIEW", current_user, "Buyer suspended pending investigation")

    _, resp, _ = _run(go, f"Buyer {buyer.buyer_code} suspended.", url_for("fraud.detail", alert_id=a.id))
    return resp


@bp.post("/sweep")
@login_required
@permission_required("fraud.review")
def sweep():
    res, resp, _ = _run(fraud_service.sweep, redirect_to=url_for("fraud.index"))
    if res is not None:
        flash(f"Integrity sweep: audit chain {'OK' if res['audit_ok'] else 'BROKEN'}, ledger "
              f"{'OK' if res['ledger_ok'] else 'TAMPERED'}, {res['alerts']} new alert(s).",
              "success" if res["audit_ok"] and res["ledger_ok"] else "danger")
    return resp

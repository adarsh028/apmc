"""Module 2 (UI) - KYC verification register, manual review, consent records, expiry monitoring."""
from datetime import date, timedelta

from flask import Blueprint, abort, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Buyer, Driver, Farmer, Transporter, Vehicle
from app.models.kyc import ConsentRecord, KycIdType, KycVerification
from app.services import kyc_service
from app.utils.helpers import paginate
from app.utils.permissions import Role, permission_required
from app.utils.web import get_or_404, run

bp = Blueprint("kyc", __name__, url_prefix="/kyc")
SUBJECTS = {"farmer": Farmer, "buyer": Buyer, "transporter": Transporter, "driver": Driver, "vehicle": Vehicle}


def _guard():
    if not (current_user.can("kyc.verify") or current_user.role in (Role.AUDITOR, Role.ADMIN)):
        abort(403)


def subject_of(kv):
    model = SUBJECTS.get(kv.subject_type)
    return db.session.get(model, kv.subject_id) if model else None


def subject_link(kv):
    ep = {"farmer": ("farmers.detail", "farmer_id"), "buyer": ("buyers.detail", "buyer_id"),
          "transporter": ("transporters.detail", "transporter_id")}.get(kv.subject_type)
    if ep:
        return url_for(ep[0], **{ep[1]: kv.subject_id})
    s = subject_of(kv)
    if s is not None and hasattr(s, "transporter_id"):
        return url_for("transporters.detail", transporter_id=s.transporter_id)
    return None


@bp.get("/")
@login_required
def index():
    _guard()
    tab = request.args.get("tab", "all")
    q = KycVerification.query
    for f in ("status", "id_type", "subject_type", "method"):
        if request.args.get(f):
            q = q.filter(getattr(KycVerification, f) == request.args[f])
    if request.args.get("current") == "1":
        q = q.filter(KycVerification.is_current.is_(True))
    if tab == "expiring":
        q = q.filter(KycVerification.status == "VERIFIED", KycVerification.is_current.is_(True),
                     KycVerification.expires_at.isnot(None),
                     KycVerification.expires_at <= date.today() + timedelta(days=60))
    if tab == "review":
        q = q.filter(KycVerification.status.in_(["REJECTED", "PENDING"]), KycVerification.is_current.is_(True))
    page = paginate(q, [KycVerification.masked_value, KycVerification.reference, KycVerification.name_on_record],
                    {"created": KycVerification.created_at, "status": KycVerification.status,
                     "type": KycVerification.id_type, "expires": KycVerification.expires_at},
                    KycVerification.id.desc())
    consents = None
    if tab == "consents":
        consents = paginate(ConsentRecord.query, [ConsentRecord.purpose, ConsentRecord.subject_type],
                            {"given": ConsentRecord.given_at}, ConsentRecord.id.desc())
    stats = dict(db.session.query(KycVerification.status, db.func.count(KycVerification.id))
                 .filter(KycVerification.is_current.is_(True)).group_by(KycVerification.status).all())
    names = {}
    for kv in page.items:
        s = subject_of(kv)
        names[kv.id] = (kyc_service.subject_name(s) if s else "-", subject_link(kv))
    return render_template("kyc/index.html", page=page, tab=tab, stats=stats, names=names, consents=consents,
                           KycIdType=KycIdType, subjects=list(SUBJECTS.keys()))


@bp.post("/<int:kv_id>/review")
@login_required
@permission_required("kyc.verify")
def review(kv_id):
    kv = get_or_404(KycVerification, kv_id)
    approve = request.form.get("decision") == "approve"
    _, resp, _ = run(lambda: kyc_service.manual_review(kv, current_user, approve, request.form.get("reason")),
                     "KYC review recorded.", request.referrer or url_for("kyc.index"))
    return resp


@bp.post("/run-expiry")
@login_required
@permission_required("kyc.verify")
def run_expiry():
    _, resp, _ = run(lambda: kyc_service.expire_and_remind(30), lambda r: f"Expired {r['expired']}, reminded {r['reminded']}.",
                     url_for("kyc.index", tab="expiring"))
    return resp

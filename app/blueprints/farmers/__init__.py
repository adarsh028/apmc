"""Module 3 (UI) - Farmer management (APMC staff)."""
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Apmc, BankAccount, Commodity, Farmer, ProduceLot, SaleOrder, SourceLocation, User
from app.models.farmer import CropRecord, Landholding
from app.models.kyc import KycIdType
from app.services import audit_service, auth_service, kyc_service, party_service
from app.utils.helpers import paginate, utcnow
from app.utils.permissions import Role, permission_required
from app.utils.web import apmc_scope, form_data, get_or_404, run

bp = Blueprint("farmers", __name__, url_prefix="/farmers")

STATUSES = ["PENDING", "APPROVED", "REJECTED", "SUSPENDED"]


def _view_perm():
    if not (current_user.can("farmer.manage") or current_user.role in (Role.AUDITOR, Role.ADMIN)):
        abort(403)


def _farmer(farmer_id):
    f = get_or_404(Farmer, farmer_id)
    if current_user.role != Role.ADMIN and current_user.apmc_id and f.apmc_id != current_user.apmc_id:
        abort(403)
    return f


@bp.get("/")
@login_required
def index():
    _view_perm()
    q = apmc_scope(Farmer.query, Farmer.apmc_id)
    if request.args.get("status"):
        q = q.filter(Farmer.status == request.args["status"])
    if request.args.get("village"):
        q = q.filter(Farmer.village == request.args["village"])
    page = paginate(q, [Farmer.full_name, Farmer.farmer_code, Farmer.mobile, Farmer.village, Farmer.apmc_reg_no],
                    {"code": Farmer.farmer_code, "name": Farmer.full_name, "village": Farmer.village,
                     "status": Farmer.status, "created": Farmer.created_at}, Farmer.id.desc())
    counts = dict(apmc_scope(db.session.query(Farmer.status, db.func.count(Farmer.id)), Farmer.apmc_id)
                  .group_by(Farmer.status).all())
    villages = [v for (v,) in apmc_scope(db.session.query(Farmer.village).distinct(), Farmer.apmc_id) if v]
    return render_template("farmers/index.html", page=page, counts=counts, statuses=STATUSES, villages=sorted(villages))


@bp.route("/new", methods=["GET", "POST"])
@login_required
@permission_required("farmer.manage")
def new():
    apmcs = Apmc.query.filter_by(active=True).all()
    if request.method == "POST":
        data = form_data(dates=("dob",))
        apmc_id = int(data.get("apmc_id") or current_user.apmc_id or 0)

        def create():
            user = None
            temp = None
            if data.get("create_login"):
                temp = "Frm@" + __import__("secrets").token_hex(3) + "1A"
                user = auth_service.register({"username": data.get("username"), "full_name": data.get("full_name"),
                                              "phone": data.get("mobile"), "email": data.get("email"),
                                              "password": temp, "preferred_lang": data.get("preferred_lang") or "mr"},
                                             role=Role.FARMER, created_by=current_user, apmc_id=apmc_id)
            f = party_service.create_farmer(user, data, apmc_id)
            audit_service.log("farmer_assisted_registration", "RECORD", f, remarks="registered at APMC service centre")
            return f, temp

        res, resp, err = run(create)
        if err is not None:
            return render_template("farmers/new.html", apmcs=apmcs, data=data, errors=err.details), 400
        f, temp = res
        flash(_msg_created(f, temp), "success")
        return redirect(url_for("farmers.detail", farmer_id=f.id))
    return render_template("farmers/new.html", apmcs=apmcs, data={"apmc_id": current_user.apmc_id,
                                                                    "state": "Maharashtra"}, errors={})


def _msg_created(f, temp):
    m = f"Farmer {f.farmer_code} registered."
    if temp:
        m += f" Login created with temporary password {temp} (share securely; must be changed at first login)."
    return m


@bp.get("/<int:farmer_id>")
@login_required
def detail(farmer_id):
    _view_perm()
    f = _farmer(farmer_id)
    audit_service.log("farmer_viewed", "DATA_ACCESS", f)
    db.session.commit()
    tab = request.args.get("tab", "profile")
    lots = ProduceLot.query.filter_by(farmer_id=f.id).order_by(ProduceLot.id.desc()).limit(50).all()
    orders = SaleOrder.query.filter_by(farmer_id=f.id).order_by(SaleOrder.id.desc()).limit(50).all()
    return render_template("farmers/detail.html", f=f, tab=tab, kyc=kyc_service.history(f),
                           banks=party_service.bank_accounts("farmer", f.id), lots=lots, orders=orders,
                           landholdings=f.landholdings.order_by(Landholding.id).all(),
                           crops=f.crops.order_by(CropRecord.year.desc()).all(),
                           sources=SourceLocation.query.filter_by(farmer_id=f.id).all(),
                           commodities=Commodity.query.filter_by(active=True).all(), KycIdType=KycIdType,
                           id_types=kyc_service.ALLOWED["farmer"], current_year=date.today().year,
                           has_kyc=kyc_service.has_verified(f, kyc_service.ALLOWED["farmer"]),
                           has_bank=BankAccount.query.filter_by(owner_type="farmer", owner_id=f.id, verified=True).count() > 0)


@bp.post("/<int:farmer_id>/status")
@login_required
@permission_required("farmer.manage")
def set_status(farmer_id):
    f = _farmer(farmer_id)
    status = request.form.get("status")
    _, resp, _ = run(lambda: party_service.set_party_status(f, status, current_user, request.form.get("reason")),
                     f"Farmer status set to {status}.", url_for("farmers.detail", farmer_id=f.id))
    return resp


@bp.post("/<int:farmer_id>/grade")
@login_required
@permission_required("farmer.manage")
def set_grade(farmer_id):
    f = _farmer(farmer_id)
    _, resp, _ = run(lambda: party_service.set_farmer_grade(f, request.form.get("grade"), current_user),
                     "Farmer grade updated.", url_for("farmers.detail", farmer_id=f.id))
    return resp


@bp.post("/<int:farmer_id>/landholdings")
@login_required
@permission_required("farmer.manage")
def add_landholding(farmer_id):
    f = _farmer(farmer_id)
    _, resp, _ = run(lambda: party_service.add_landholding(f, form_data(floats=("lat", "lng")), current_user),
                     "Landholding added.", url_for("farmers.detail", farmer_id=f.id, tab="land"))
    return resp


@bp.post("/landholdings/<int:lh_id>/verify")
@login_required
@permission_required("farmer.manage")
def verify_landholding(lh_id):
    lh = get_or_404(Landholding, lh_id)
    _farmer(lh.farmer_id)
    _, resp, _ = run(lambda: party_service.verify_landholding(lh, current_user), "Landholding verified.",
                     url_for("farmers.detail", farmer_id=lh.farmer_id, tab="land"))
    return resp


@bp.post("/<int:farmer_id>/crops")
@login_required
@permission_required("farmer.manage")
def add_crop(farmer_id):
    f = _farmer(farmer_id)
    data = form_data(dates=("sowing_date", "expected_harvest"))
    _, resp, _ = run(lambda: party_service.add_crop(f, data, current_user), "Crop record added.",
                     url_for("farmers.detail", farmer_id=f.id, tab="land"))
    return resp


@bp.post("/<int:farmer_id>/bank")
@login_required
@permission_required("farmer.manage")
def add_bank(farmer_id):
    f = _farmer(farmer_id)
    _, resp, _ = run(lambda: party_service.add_bank_account("farmer", f.id, form_data(), current_user),
                     "Bank account verified and saved.", url_for("farmers.detail", farmer_id=f.id, tab="bank"))
    return resp


@bp.post("/<int:farmer_id>/kyc")
@login_required
@permission_required("farmer.manage", "kyc.verify")
def verify_kyc(farmer_id):
    f = _farmer(farmer_id)
    kv, resp, _ = run(lambda: kyc_service.verify(f, request.form.get("id_type"), request.form.get("id_value"),
                                                 current_user, consent=bool(request.form.get("consent")),
                                                 method=request.form.get("method") or "ONLINE"),
                      redirect_to=url_for("farmers.detail", farmer_id=f.id, tab="kyc"))
    if kv is not None:
        flash(f"{KycIdType.LABELS[kv.id_type]} {kv.masked_value}: {kv.status}. {kv.remarks or ''}",
              "success" if kv.status == "VERIFIED" else "danger")
    return resp


@bp.post("/<int:farmer_id>/sources")
@login_required
@permission_required("farmer.manage")
def add_source(farmer_id):
    f = _farmer(farmer_id)
    data = form_data(floats=("lat", "lng"), ints=("landholding_id",))

    def add():
        from app.services.errors import ValidationError

        if not data.get("name") or data.get("location_type") not in ("FARM", "WAREHOUSE", "FPO", "STORAGE",
                                                                      "COLLECTION"):
            raise ValidationError("Name and a valid location type are required")
        if data.get("lat") is None or data.get("lng") is None:
            raise ValidationError("Geolocation is required for a source location")
        s = SourceLocation(apmc_id=f.apmc_id, farmer_id=f.id, location_type=data["location_type"], name=data["name"],
                           address=data.get("address"), village=data.get("village") or f.village, lat=data["lat"],
                           lng=data["lng"], landholding_id=data.get("landholding_id"), status="APPROVED",
                           approved_by_id=current_user.id, approved_at=utcnow(), remarks="Added & authorised by APMC")
        db.session.add(s)
        db.session.flush()
        audit_service.log("source_location_authorised", "APPROVAL", s)
        return s

    _, resp, _ = run(add, "Source location authorised.", url_for("farmers.detail", farmer_id=f.id, tab="land"))
    return resp


@bp.post("/sources/<int:source_id>/decide")
@login_required
@permission_required("farmer.manage", "apmc.configure")
def decide_source(source_id):
    s = get_or_404(SourceLocation, source_id)
    status = request.form.get("status")

    def decide():
        from app.services.errors import ValidationError

        if status not in ("APPROVED", "REJECTED", "SUSPENDED"):
            raise ValidationError("Invalid decision")
        if status != "APPROVED" and not request.form.get("reason"):
            raise ValidationError("Reason is required")
        s.status, s.remarks = status, request.form.get("reason") or s.remarks
        s.approved_by_id, s.approved_at = current_user.id, utcnow()
        audit_service.log(f"source_location_{status.lower()}", "APPROVAL", s, remarks=request.form.get("reason"))

    _, resp, _ = run(decide, f"Source location {status.lower()}.", request.referrer or url_for("apmc.index"))
    return resp


@bp.get("/users/search")
@login_required
@permission_required("farmer.manage")
def user_search():
    """Small JSON helper: farmer users without a profile (for linking)."""
    q = request.args.get("q", "")
    rows = User.query.filter(User.role == Role.FARMER, User.full_name.ilike(f"%{q}%")).limit(10).all()
    return {"results": [{"id": u.id, "name": u.full_name, "username": u.username} for u in rows if u.party is None]}

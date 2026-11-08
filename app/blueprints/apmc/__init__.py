"""Module 6 (UI) - APMC administration: profile, yards/gates, warehouses, departments & officers,
source-location authorisation, fee configuration, market settings, approval workflow, inspection calendar."""
from datetime import date, timedelta

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import (
    Apmc,
    ApprovalRule,
    Commodity,
    Department,
    FeeConfig,
    Gate,
    InspectionSchedule,
    MarketSetting,
    MarketYard,
    SourceLocation,
    User,
    Warehouse,
)
from app.services import audit_service
from app.services.errors import ValidationError
from app.utils.helpers import utcnow
from app.utils.permissions import Role, permission_required
from app.utils.web import form_data, get_or_404, run

bp = Blueprint("apmc", __name__, url_prefix="/apmc")
TABS = ["profile", "yards", "warehouses", "departments", "sources", "fees", "market", "workflow", "inspections"]


def _apmc():
    """Admin may switch APMC with ?apmc_id=; officers are bound to their APMC."""
    if current_user.role == Role.ADMIN:
        aid = request.values.get("apmc_id", type=int) or current_user.apmc_id
        a = db.session.get(Apmc, aid) if aid else Apmc.query.order_by(Apmc.id).first()
    else:
        a = db.session.get(Apmc, current_user.apmc_id) if current_user.apmc_id else None
    if a is None:
        abort(404)
    return a


def _own(obj_apmc_id):
    if current_user.role != Role.ADMIN and obj_apmc_id != current_user.apmc_id:
        abort(403)


def _back(a, tab):
    return url_for("apmc.index", tab=tab, apmc_id=a.id)


@bp.get("/")
@login_required
@permission_required("apmc.configure")
def index():
    a = _apmc()
    tab = request.args.get("tab", "profile")
    if tab not in TABS:
        tab = "profile"
    ctx = {"a": a, "tab": tab, "apmcs": Apmc.query.order_by(Apmc.name).all(),
           "commodities": Commodity.query.filter_by(active=True).order_by(Commodity.name).all()}
    if tab == "yards":
        ctx["yards"] = a.yards.order_by(MarketYard.id).all()
    elif tab == "warehouses":
        ctx["warehouses"] = a.warehouses.order_by(Warehouse.id).all()
    elif tab == "departments":
        ctx["departments"] = a.departments.order_by(Department.id).all()
        ctx["staff"] = User.query.filter(User.apmc_id == a.id, User.role.in_(Role.STAFF)).order_by(User.full_name).all()
        ctx["staff_roles"] = [r for r in Role.STAFF if r != Role.ADMIN]
    elif tab == "sources":
        status = request.args.get("status") or "PENDING"
        ctx["status"] = status
        ctx["sources"] = SourceLocation.query.filter_by(apmc_id=a.id, status=status).order_by(SourceLocation.id.desc()).all()
        ctx["counts"] = dict(db.session.query(SourceLocation.status, db.func.count(SourceLocation.id))
                             .filter_by(apmc_id=a.id).group_by(SourceLocation.status).all())
        ctx["warehouses"] = a.warehouses.all()
    elif tab == "fees":
        ctx["fees"] = FeeConfig.query.filter_by(apmc_id=a.id).order_by(FeeConfig.commodity_id.is_(None).desc(),
                                                                       FeeConfig.effective_from.desc()).all()
        ctx["today"] = date.today()
    elif tab == "market":
        ctx["settings"] = MarketSetting.query.filter_by(apmc_id=a.id).all()
    elif tab == "workflow":
        ctx["rules"] = ApprovalRule.query.filter_by(apmc_id=a.id).order_by(ApprovalRule.id).all()
        ctx["roles"] = Role.STAFF
    elif tab == "inspections":
        start = date.fromisoformat(request.args["from"]) if request.args.get("from") else date.today()
        days = [start + timedelta(days=i) for i in range(7)]
        from app.models import ProduceLot

        rows = (InspectionSchedule.query.join(ProduceLot, InspectionSchedule.lot_id == ProduceLot.id)
                .filter(ProduceLot.apmc_id == a.id, InspectionSchedule.scheduled_at >= start,
                        InspectionSchedule.scheduled_at < start + timedelta(days=7))
                .order_by(InspectionSchedule.scheduled_at).all())
        by_day = {d: [] for d in days}
        for r in rows:
            by_day.setdefault(r.scheduled_at.date(), []).append(r)
        inspectors = User.query.filter(User.apmc_id == a.id, User.role == Role.INSPECTOR).all()
        load = {i.id: sum(1 for r in rows if r.inspector_id == i.id) for i in inspectors}
        ctx.update(days=days, by_day=by_day, start=start, inspectors=inspectors, load=load,
                   prev=(start - timedelta(days=7)).isoformat(), next=(start + timedelta(days=7)).isoformat())
    return render_template("apmc/index.html", **ctx)


# ---------------------------------------------------------------- profile
@bp.post("/profile")
@login_required
@permission_required("apmc.configure")
def profile():
    a = _apmc()
    data = form_data(floats=("lat", "lng"))

    def save():
        if not data.get("name"):
            raise ValidationError("Name is required")
        old = a.to_dict()
        for f in ("name", "district", "state", "address", "phone", "email", "licence_no", "lat", "lng"):
            if f in data:
                setattr(a, f, data.get(f))
        audit_service.log("apmc_profile_updated", "RECORD", a, old=old, new=a)

    _, resp, _ = run(save, "APMC profile updated.", _back(a, "profile"))
    return resp


@bp.post("/new")
@login_required
@permission_required("admin.system")
def create_apmc():
    data = form_data(floats=("lat", "lng"))

    def create():
        if not data.get("code") or not data.get("name"):
            raise ValidationError("Code and name are required")
        if Apmc.query.filter_by(code=data["code"].upper()).first():
            raise ValidationError("APMC code already exists")
        a = Apmc(code=data["code"].upper(), name=data["name"], district=data.get("district"), state=data.get("state"),
                 lat=data.get("lat"), lng=data.get("lng"))
        db.session.add(a)
        db.session.flush()
        today = date.today()
        db.session.add(FeeConfig(apmc_id=a.id, market_fee_pct=1.0, supervision_cess_pct=0.05, effective_from=today))
        db.session.add(MarketSetting(apmc_id=a.id, commodity_id=None))
        audit_service.log("apmc_created", "RECORD", a, new=a)
        return a

    a, resp, err = run(create, "APMC created with default fee and market settings.")
    if err is not None:
        return resp
    return redirect(url_for("apmc.index", apmc_id=a.id))


# ---------------------------------------------------------------- yards / gates / warehouses
@bp.post("/yards")
@login_required
@permission_required("apmc.configure")
def add_yard():
    a = _apmc()
    data = form_data(floats=("lat", "lng"))

    def add():
        if not data.get("code") or not data.get("name"):
            raise ValidationError("Code and name are required")
        if MarketYard.query.filter_by(apmc_id=a.id, code=data["code"]).first():
            raise ValidationError("Yard code already exists")
        y = MarketYard(apmc_id=a.id, code=data["code"], name=data["name"], address=data.get("address"),
                       lat=data.get("lat"), lng=data.get("lng"))
        db.session.add(y)
        db.session.flush()
        audit_service.log("yard_added", "RECORD", y, apmc_id=a.id)

    _, resp, _ = run(add, "Market yard added.", _back(a, "yards"))
    return resp


@bp.post("/yards/<int:yard_id>/gates")
@login_required
@permission_required("apmc.configure")
def add_gate(yard_id):
    y = get_or_404(MarketYard, yard_id)
    _own(y.apmc_id)
    data = form_data(floats=("lat", "lng"))

    def add():
        if not data.get("code") or not data.get("name"):
            raise ValidationError("Code and name are required")
        if data.get("gate_type") not in ("IN", "OUT", "BOTH"):
            raise ValidationError("Invalid gate type")
        g = Gate(yard_id=y.id, code=data["code"], name=data["name"], gate_type=data["gate_type"], lat=data.get("lat"),
                 lng=data.get("lng"))
        db.session.add(g)
        db.session.flush()
        audit_service.log("gate_added", "RECORD", g, apmc_id=y.apmc_id)

    _, resp, _ = run(add, "Gate added.", url_for("apmc.index", tab="yards", apmc_id=y.apmc_id))
    return resp


@bp.post("/<string:kind>/<int:obj_id>/toggle")
@login_required
@permission_required("apmc.configure")
def toggle(kind, obj_id):
    model = {"yard": MarketYard, "gate": Gate, "warehouse": Warehouse, "fee": FeeConfig}.get(kind)
    if model is None:
        abort(404)
    obj = get_or_404(model, obj_id)
    apmc_id = obj.yard.apmc_id if kind == "gate" else obj.apmc_id
    _own(apmc_id)

    def flip():
        obj.active = not obj.active
        if kind == "fee" and not obj.active and obj.effective_to is None:
            obj.effective_to = date.today()
        audit_service.log(f"{kind}_{'activated' if obj.active else 'deactivated'}", "RECORD", obj, apmc_id=apmc_id)

    tab = {"yard": "yards", "gate": "yards", "warehouse": "warehouses", "fee": "fees"}[kind]
    _, resp, _ = run(flip, "Updated.", url_for("apmc.index", tab=tab, apmc_id=apmc_id))
    return resp


@bp.post("/warehouses")
@login_required
@permission_required("apmc.configure")
def add_warehouse():
    a = _apmc()
    data = form_data(floats=("lat", "lng"), decimals=("capacity_mt",))

    def add():
        if not data.get("name"):
            raise ValidationError("Name is required")
        w = Warehouse(apmc_id=a.id, code=data.get("code"), name=data["name"], operator=data.get("operator"),
                      capacity_mt=data.get("capacity_mt"), address=data.get("address"), lat=data.get("lat"),
                      lng=data.get("lng"), wdra_reg_no=data.get("wdra_reg_no"))
        db.session.add(w)
        db.session.flush()
        if data.get("as_source"):
            db.session.add(SourceLocation(apmc_id=a.id, location_type="WAREHOUSE", name=w.name, address=w.address,
                                          lat=w.lat, lng=w.lng, warehouse_id=w.id, status="APPROVED",
                                          approved_by_id=current_user.id, approved_at=utcnow()))
        audit_service.log("warehouse_added", "RECORD", w, apmc_id=a.id)

    _, resp, _ = run(add, "Warehouse added.", _back(a, "warehouses"))
    return resp


# ---------------------------------------------------------------- departments & officers
@bp.post("/departments")
@login_required
@permission_required("apmc.configure")
def add_department():
    a = _apmc()

    def add():
        name = (request.form.get("name") or "").strip()
        if not name:
            raise ValidationError("Department name is required")
        d = Department(apmc_id=a.id, name=name, head_user_id=request.form.get("head_user_id", type=int))
        db.session.add(d)
        db.session.flush()
        audit_service.log("department_added", "RECORD", d, apmc_id=a.id)

    _, resp, _ = run(add, "Department added.", _back(a, "departments"))
    return resp


@bp.post("/departments/<int:dept_id>/head")
@login_required
@permission_required("apmc.configure")
def set_head(dept_id):
    d = get_or_404(Department, dept_id)
    _own(d.apmc_id)

    def save():
        d.head_user_id = request.form.get("head_user_id", type=int)
        audit_service.log("department_head_set", "RECORD", d, apmc_id=d.apmc_id)

    _, resp, _ = run(save, "Department head updated.", url_for("apmc.index", tab="departments", apmc_id=d.apmc_id))
    return resp


@bp.post("/staff/<int:user_id>")
@login_required
@permission_required("apmc.configure")
def assign_staff(user_id):
    a = _apmc()
    u = get_or_404(User, user_id)
    _own(u.apmc_id)

    def save():
        role = request.form.get("role")
        if role not in Role.STAFF or role == Role.ADMIN:
            raise ValidationError("Choose an APMC staff role")
        if u.id == current_user.id and role != u.role:
            raise ValidationError("You cannot change your own role")
        changes = []
        if role != u.role:
            changes.append(f"role:{u.role}->{role}")
            u.role = role
        dept = request.form.get("department_id", type=int)
        if dept != u.department_id:
            changes.append("department")
            u.department_id = dept
        if request.form.get("designation") is not None:
            u.designation = request.form.get("designation")
        audit_service.log("staff_role_assigned", "SECURITY", u, changes=changes, apmc_id=a.id)

    _, resp, _ = run(save, "Officer assignment updated.", _back(a, "departments"))
    return resp


# ---------------------------------------------------------------- source locations
@bp.post("/sources")
@login_required
@permission_required("apmc.configure")
def add_source():
    a = _apmc()
    data = form_data(floats=("lat", "lng"), ints=("warehouse_id",))

    def add():
        if not data.get("name") or data.get("lat") is None or data.get("lng") is None:
            raise ValidationError("Name and geolocation are required")
        if data.get("location_type") not in ("WAREHOUSE", "FPO", "STORAGE", "COLLECTION"):
            raise ValidationError("Invalid location type")
        s = SourceLocation(apmc_id=a.id, location_type=data["location_type"], name=data["name"],
                           address=data.get("address"), village=data.get("village"), lat=data["lat"], lng=data["lng"],
                           warehouse_id=data.get("warehouse_id"), status="APPROVED", approved_by_id=current_user.id,
                           approved_at=utcnow())
        db.session.add(s)
        db.session.flush()
        audit_service.log("source_location_authorised", "APPROVAL", s)

    _, resp, _ = run(add, "Common source location authorised.", url_for("apmc.index", tab="sources", apmc_id=a.id,
                                                                       status="APPROVED"))
    return resp


# ---------------------------------------------------------------- fees
@bp.post("/fees")
@login_required
@permission_required("apmc.configure")
def add_fee():
    a = _apmc()
    data = form_data(dates=("effective_from",), ints=("commodity_id",),
                     decimals=("market_fee_pct", "supervision_cess_pct", "farmer_deduction_pct", "handling_per_unit",
                               "weighing_per_unit", "transport_rate_per_km_unit", "gst_pct_on_fee"))

    def add():
        eff = data.get("effective_from")
        if eff is None:
            raise ValidationError("Effective-from date is required")
        if eff < date.today() and current_user.role != Role.ADMIN:
            raise ValidationError("Fee changes cannot be back-dated")
        for f in ("market_fee_pct", "supervision_cess_pct", "farmer_deduction_pct", "gst_pct_on_fee"):
            v = data.get(f) or 0
            if v < 0 or v > 25:
                raise ValidationError(f"{f.replace('_', ' ')} must be between 0 and 25%")
        for f in ("handling_per_unit", "weighing_per_unit", "transport_rate_per_km_unit"):
            if (data.get(f) or 0) < 0:
                raise ValidationError("Charges cannot be negative")
        cid = data.get("commodity_id")
        prev = FeeConfig.query.filter(FeeConfig.apmc_id == a.id, FeeConfig.commodity_id.is_(None) if cid is None
                                      else FeeConfig.commodity_id == cid, FeeConfig.active.is_(True),
                                      FeeConfig.effective_to.is_(None)).all()
        for p in prev:
            if p.effective_from >= eff:
                raise ValidationError(f"An active version already starts on {p.effective_from}; choose a later date")
            p.effective_to = eff - timedelta(days=1)
        f = FeeConfig(apmc_id=a.id, commodity_id=cid, effective_from=eff,
                      **{k: data.get(k) or 0 for k in ("market_fee_pct", "supervision_cess_pct", "farmer_deduction_pct",
                                                        "handling_per_unit", "weighing_per_unit",
                                                        "transport_rate_per_km_unit", "gst_pct_on_fee")})
        db.session.add(f)
        db.session.flush()
        audit_service.log("fee_config_version_added", "APPROVAL", f, new=f, apmc_id=a.id)

    _, resp, _ = run(add, "New fee version saved; previous version end-dated. Existing sales keep their rate snapshot.",
                     _back(a, "fees"))
    return resp


# ---------------------------------------------------------------- market settings
@bp.post("/market")
@login_required
@permission_required("apmc.configure")
def save_market():
    a = _apmc()
    data = form_data(ints=("commodity_id", "auction_duration_minutes", "anti_snipe_seconds", "farmer_accept_hours"),
                     decimals=("min_increment", "quantity_tolerance_pct", "min_deposit_pct"), bools=("trading_open",))

    def save():
        cid = data.get("commodity_id")
        if (data.get("min_increment") or 0) <= 0:
            raise ValidationError("Minimum increment must be positive")
        if not 0 <= (data.get("anti_snipe_seconds") or 0) <= 600:
            raise ValidationError("Anti-snipe window must be 0-600 seconds")
        if not 1 <= (data.get("farmer_accept_hours") or 24) <= 168:
            raise ValidationError("Farmer acceptance window must be 1-168 hours")
        ms = MarketSetting.query.filter_by(apmc_id=a.id, commodity_id=cid).first()
        if ms is None:
            ms = MarketSetting(apmc_id=a.id, commodity_id=cid)
            db.session.add(ms)
        for f in ("min_increment", "auction_duration_minutes", "anti_snipe_seconds", "farmer_accept_hours",
                  "quantity_tolerance_pct", "min_deposit_pct"):
            if data.get(f) is not None:
                setattr(ms, f, data[f])
        ms.trading_open = data["trading_open"]
        db.session.flush()
        audit_service.log("market_setting_saved", "APPROVAL", ms, apmc_id=a.id)

    _, resp, _ = run(save, "Market setting saved.", _back(a, "market"))
    return resp


@bp.post("/market/<int:ms_id>/delete")
@login_required
@permission_required("apmc.configure")
def delete_market(ms_id):
    ms = get_or_404(MarketSetting, ms_id)
    _own(ms.apmc_id)

    def delete():
        if ms.commodity_id is None:
            raise ValidationError("The default setting cannot be removed")
        audit_service.log("market_setting_removed", "APPROVAL", ms, apmc_id=ms.apmc_id)
        db.session.delete(ms)

    _, resp, _ = run(delete, "Commodity override removed.", url_for("apmc.index", tab="market", apmc_id=ms.apmc_id))
    return resp


# ---------------------------------------------------------------- workflow
@bp.post("/workflow/<int:rule_id>")
@login_required
@permission_required("apmc.configure")
def save_rule(rule_id):
    r = get_or_404(ApprovalRule, rule_id)
    _own(r.apmc_id)

    def save():
        role = request.form.get("required_role")
        if role not in Role.STAFF:
            raise ValidationError("Invalid role")
        r.required_role = role
        r.enabled = request.form.get("enabled") == "1"
        r.auto_approve = request.form.get("auto_approve") == "1"
        audit_service.log("approval_rule_updated", "APPROVAL", r, apmc_id=r.apmc_id,
                          remarks=f"{r.stage}: role={role} enabled={r.enabled} auto={r.auto_approve}")
        # keep platform-level switches in sync for the stages enforced in services
        from app.services import settings_service

        if r.stage == "AUCTION_RESULT":
            settings_service.set_value("workflow.require_apmc_auction_approval", r.enabled and not r.auto_approve,
                                       current_user.id)
        if r.stage == "LOT_VERIFICATION":
            settings_service.set_value("workflow.require_lot_verification", r.enabled and not r.auto_approve,
                                       current_user.id)

    _, resp, _ = run(save, "Approval rule updated.", url_for("apmc.index", tab="workflow", apmc_id=r.apmc_id))
    return resp


@bp.post("/inspections/<int:sch_id>/cancel")
@login_required
@permission_required("apmc.configure", "lot.verify")
def cancel_inspection(sch_id):
    s = get_or_404(InspectionSchedule, sch_id)
    _own(s.lot.apmc_id)

    def cancel():
        if s.status != "SCHEDULED":
            raise ValidationError("Only scheduled inspections can be cancelled")
        s.status = "CANCELLED"
        s.notes = ((s.notes or "") + " | cancelled: " + (request.form.get("reason") or "")).strip(" |")
        audit_service.log("inspection_cancelled", "RECORD", s, remarks=request.form.get("reason"))

    _, resp, _ = run(cancel, "Inspection cancelled; reschedule from the lot page.",
                     url_for("apmc.index", tab="inspections", apmc_id=s.lot.apmc_id))
    return resp

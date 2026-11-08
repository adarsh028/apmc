"""Module 7 masters (UI) - commodities, varieties, grades, quality parameters, grade-spec matrix."""
from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Commodity, Grade, GradeSpec, QualityParameter, Variety
from app.services import audit_service
from app.services.errors import ValidationError
from app.utils.helpers import to_float
from app.utils.permissions import Role, permission_required
from app.utils.web import form_data, get_or_404, run

bp = Blueprint("commodities", __name__, url_prefix="/commodities")
CATEGORIES = ["CEREAL", "PULSE", "OILSEED", "FIBRE", "VEGETABLE", "FRUIT", "SPICE", "OTHER"]
UNITS = ["QTL", "KG", "MT"]


def _view():
    if not (current_user.can("commodity.manage") or current_user.role in (Role.INSPECTOR, Role.ADMIN)):
        abort(403)


@bp.get("/")
@login_required
def index():
    _view()
    rows = Commodity.query.order_by(Commodity.active.desc(), Commodity.name).all()
    sel = request.args.get("id", type=int)
    c = db.session.get(Commodity, sel) if sel else (rows[0] if rows else None)
    matrix = {}
    if c:
        for g in c.grades:
            for s in g.specs:
                matrix[(g.id, s.parameter_id)] = s.limit_value
    return render_template("commodities/index.html", rows=rows, c=c, matrix=matrix, categories=CATEGORIES, units=UNITS,
                           grades=c.grades.all() if c else [], params=c.parameters.order_by(QualityParameter.id).all()
                           if c else [], varieties=c.varieties.order_by(Variety.name).all() if c else [])


def _back(c):
    return url_for("commodities.index", id=c.id)


@bp.post("/save")
@login_required
@permission_required("commodity.manage")
def save():
    data = form_data(decimals=("msp_per_unit",), bools=("perishable", "active"))
    cid = request.form.get("id", type=int)

    def do():
        if not data.get("code") or not data.get("name"):
            raise ValidationError("Code and name are required")
        if data.get("category") not in CATEGORIES or data.get("unit") not in UNITS:
            raise ValidationError("Choose a valid category and unit")
        code = data["code"].upper()
        dup = Commodity.query.filter(Commodity.code == code, Commodity.id != (cid or 0)).first()
        if dup:
            raise ValidationError("Commodity code already exists")
        c = db.session.get(Commodity, cid) if cid else Commodity()
        old = c.to_dict() if cid else None
        c.code, c.name, c.name_hi, c.name_mr = code, data["name"], data.get("name_hi"), data.get("name_mr")
        c.category, c.unit, c.hsn_code, c.msp_per_unit = data["category"], data["unit"], data.get("hsn_code"), \
            data.get("msp_per_unit")
        c.perishable, c.active = data["perishable"], data["active"] if cid else True
        if not cid:
            db.session.add(c)
        db.session.flush()
        audit_service.log("commodity_saved", "RECORD", c, old=old, new=c)
        return c

    c, resp, err = run(do, "Commodity saved.")
    return resp if err else redirect(_back(c))


@bp.post("/<int:cid>/varieties")
@login_required
@permission_required("commodity.manage")
def add_variety(cid):
    c = get_or_404(Commodity, cid)

    def do():
        name = (request.form.get("name") or "").strip()
        if not name:
            raise ValidationError("Variety name required")
        if c.varieties.filter(db.func.lower(Variety.name) == name.lower()).first():
            raise ValidationError("Variety already exists")
        v = Variety(commodity_id=c.id, name=name)
        db.session.add(v)
        db.session.flush()
        audit_service.log("variety_added", "RECORD", v)

    _, resp, _ = run(do, "Variety added.", _back(c))
    return resp


@bp.post("/varieties/<int:vid>/toggle")
@login_required
@permission_required("commodity.manage")
def toggle_variety(vid):
    v = get_or_404(Variety, vid)

    def do():
        v.active = not v.active
        audit_service.log("variety_toggled", "RECORD", v, remarks=str(v.active))

    _, resp, _ = run(do, "Variety updated.", url_for("commodities.index", id=v.commodity_id))
    return resp


@bp.post("/<int:cid>/parameters")
@login_required
@permission_required("commodity.manage")
def add_parameter(cid):
    c = get_or_404(Commodity, cid)
    data = form_data(floats=("min_value", "max_value"), bools=("higher_is_better", "mandatory", "lab_only"))

    def do():
        if not data.get("code") or not data.get("name"):
            raise ValidationError("Code and name are required")
        code = data["code"].upper()
        if c.parameters.filter_by(code=code).first():
            raise ValidationError("Parameter code exists for this commodity")
        if data.get("min_value") is not None and data.get("max_value") is not None and data["min_value"] > data["max_value"]:
            raise ValidationError("Min must not exceed max")
        p = QualityParameter(commodity_id=c.id, code=code, name=data["name"], unit=data.get("unit") or "%",
                             min_value=data.get("min_value"), max_value=data.get("max_value"),
                             higher_is_better=data["higher_is_better"], mandatory=data["mandatory"],
                             lab_only=data["lab_only"])
        db.session.add(p)
        db.session.flush()
        audit_service.log("quality_parameter_added", "RECORD", p)

    _, resp, _ = run(do, "Quality parameter added.", _back(c))
    return resp


@bp.post("/parameters/<int:pid>/delete")
@login_required
@permission_required("commodity.manage")
def delete_parameter(pid):
    p = get_or_404(QualityParameter, pid)
    cid = p.commodity_id

    def do():
        from app.models.quality import InspectionReading

        if InspectionReading.query.filter_by(parameter_id=p.id).first():
            raise ValidationError("Parameter has inspection readings; mark it non-mandatory instead")
        GradeSpec.query.filter_by(parameter_id=p.id).delete()
        audit_service.log("quality_parameter_deleted", "RECORD", p)
        db.session.delete(p)

    _, resp, _ = run(do, "Parameter removed.", url_for("commodities.index", id=cid))
    return resp


@bp.post("/<int:cid>/grades")
@login_required
@permission_required("commodity.manage")
def add_grade(cid):
    c = get_or_404(Commodity, cid)
    data = form_data(ints=("rank",))

    def do():
        if not data.get("code") or not data.get("name"):
            raise ValidationError("Code and name are required")
        code = data["code"].upper()
        if c.grades.filter_by(code=code).first():
            raise ValidationError("Grade code exists")
        g = Grade(commodity_id=c.id, code=code, name=data["name"], rank=data.get("rank") or (c.grades.count() + 1))
        db.session.add(g)
        db.session.flush()
        audit_service.log("grade_added", "RECORD", g)

    _, resp, _ = run(do, "Grade added.", _back(c))
    return resp


@bp.post("/<int:cid>/matrix")
@login_required
@permission_required("commodity.manage")
def save_matrix(cid):
    """Grade-spec matrix editor: field names spec_<grade_id>_<param_id>; ranks rank_<grade_id>."""
    c = get_or_404(Commodity, cid)

    def do():
        grades = {g.id: g for g in c.grades}
        params = {p.id: p for p in c.parameters}
        changes = 0
        for gid, g in grades.items():
            r = request.form.get(f"rank_{gid}", type=int)
            if r is not None and r != g.rank:
                g.rank = r
                changes += 1
            existing = {s.parameter_id: s for s in g.specs}
            for pid, p in params.items():
                raw = request.form.get(f"spec_{gid}_{pid}")
                val = to_float(raw)
                if raw not in (None, "") and val is None:
                    raise ValidationError(f"Invalid number for {g.code}/{p.code}")
                if val is not None and ((p.min_value is not None and val < p.min_value) or
                                        (p.max_value is not None and val > p.max_value)):
                    raise ValidationError(f"{g.code}/{p.code}: limit outside parameter range")
                s = existing.get(pid)
                if val is None and s is not None:
                    db.session.delete(s)
                    changes += 1
                elif val is not None and s is None:
                    db.session.add(GradeSpec(grade_id=gid, parameter_id=pid, limit_value=val))
                    changes += 1
                elif s is not None and s.limit_value != val:
                    s.limit_value = val
                    changes += 1
        ranks = [g.rank for g in grades.values()]
        if len(ranks) != len(set(ranks)):
            raise ValidationError("Grade ranks must be unique (1 = best)")
        audit_service.log("grade_matrix_saved", "RECORD", c, remarks=f"{changes} change(s)")
        return changes

    _, resp, _ = run(do, lambda n: f"Grade specification saved ({n} change(s)).", _back(c))
    return resp


@bp.post("/<int:cid>/toggle")
@login_required
@permission_required("commodity.manage")
def toggle(cid):
    c = get_or_404(Commodity, cid)

    def do():
        c.active = not c.active
        audit_service.log("commodity_toggled", "RECORD", c, remarks=str(c.active))

    _, resp, _ = run(do, "Commodity updated.", _back(c))
    return resp

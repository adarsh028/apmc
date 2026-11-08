"""Module 8 (UI) - weighment & quality inspection, lab tests, re-test/appeal, weighbridge simulator."""
from flask import Blueprint, abort, current_app, make_response, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.integrations.devices.base import device_payload, sign_reading
from app.models import InspectionSchedule, ProduceLot, User
from app.models.quality import Inspection, LabTest, QualityAppeal, WeighbridgeTicket
from app.services import quality_service
from app.services.errors import ValidationError
from app.utils.helpers import utcnow
from app.utils.permissions import Role, permission_required
from app.utils.web import form_data, get_or_404, run

bp = Blueprint("quality", __name__, url_prefix="/quality")


def _scope(q):
    if current_user.role != Role.ADMIN and current_user.apmc_id:
        return q.join(ProduceLot, ProduceLot.id == Inspection.lot_id).filter(ProduceLot.apmc_id == current_user.apmc_id)
    return q


def _can_view(insp):
    u = current_user
    if u.role == Role.FARMER:
        return u.party is not None and insp.lot.farmer_id == u.party.id
    if u.role in Role.STAFF:
        return u.role in (Role.ADMIN, Role.AUDITOR) or not u.apmc_id or insp.lot.apmc_id == u.apmc_id
    if u.role == Role.BUYER:
        return insp.status == "APPROVED"
    return False


def _insp_or_404(inspection_id):
    insp = get_or_404(Inspection, inspection_id)
    if not _can_view(insp):
        abort(403)
    return insp


@bp.get("/")
@login_required
@permission_required("inspection.perform", "inspection.approve")
def index():
    u = current_user
    scheduled = (InspectionSchedule.query.filter_by(status="SCHEDULED")
                 .filter((InspectionSchedule.inspector_id == u.id) if u.role == Role.INSPECTOR else True)
                 .order_by(InspectionSchedule.scheduled_at).all())
    drafts = _scope(Inspection.query.filter(Inspection.status.in_(["DRAFT", "REJECTED"]))) \
        .filter((Inspection.inspector_id == u.id) if u.role == Role.INSPECTOR else True).all()
    submitted = _scope(Inspection.query.filter_by(status="SUBMITTED")).order_by(Inspection.submitted_at).all()
    recent = _scope(Inspection.query.filter(Inspection.status.in_(["APPROVED"]))).order_by(Inspection.id.desc()).limit(15).all()
    labs = LabTest.query.filter(LabTest.status.in_(["REQUESTED", "SAMPLE_RECEIVED"])).order_by(LabTest.id).all()
    appeals = QualityAppeal.query.filter_by(status="OPEN").order_by(QualityAppeal.id).all()
    tickets = WeighbridgeTicket.query.order_by(WeighbridgeTicket.id.desc()).limit(10).all()
    ready = ProduceLot.query.filter(ProduceLot.status.in_(["VERIFIED", "INSPECTION_SCHEDULED"]))
    if u.role != Role.ADMIN and u.apmc_id:
        ready = ready.filter(ProduceLot.apmc_id == u.apmc_id)
    return render_template("quality/index.html", scheduled=scheduled, drafts=drafts, submitted=submitted, recent=recent,
                           labs=labs, appeals=appeals, tickets=tickets, ready=ready.limit(20).all())


@bp.post("/start/<int:lot_id>")
@login_required
@permission_required("inspection.perform")
def start(lot_id):
    lot = get_or_404(ProduceLot, lot_id)
    sch = lot.schedules.filter_by(status="SCHEDULED").first()
    return run(lambda: quality_service.start_inspection(lot, current_user, sch), "Inspection started.",
               lambda i: url_for("quality.inspection", inspection_id=i.id))[1]


@bp.route("/inspections/<int:inspection_id>", methods=["GET", "POST"])
@login_required
def inspection(inspection_id):
    insp = _insp_or_404(inspection_id)
    lot = insp.lot
    params = quality_service.parameters_for(lot.commodity)
    failures = {}
    if request.method == "POST":
        data = form_data(floats=("lat", "lng"), ints=("bags_count",), bools=("variety_verified",))
        result, resp, err = run(lambda: quality_service.record(insp, data, current_user))
        if err is not None:
            return resp
        insp, failures = result
        if request.form.get("action") == "submit":
            return run(lambda: quality_service.submit(insp, current_user), "Report digitally signed and submitted for approval.",
                       url_for("quality.inspection", inspection_id=insp.id))[1]
        from flask import flash

        flash("Readings saved. Computed grade: " + (insp.computed_grade.code if insp.computed_grade else "none (FAIL)"),
              "success" if insp.result == "PASS" else "warning")
    else:
        readings = {r.parameter.code: r.value for r in insp.readings}
        if readings:
            _, failures = quality_service.compute_grade(lot.commodity, readings)
    tickets = WeighbridgeTicket.query.filter((WeighbridgeTicket.used.is_(False)) | (WeighbridgeTicket.id == insp.weighbridge_ticket_id)) \
        .filter((WeighbridgeTicket.lot_id.is_(None)) | (WeighbridgeTicket.lot_id == lot.id)).order_by(WeighbridgeTicket.id.desc()).all()
    inspectors = User.query.filter(User.role.in_([Role.INSPECTOR, Role.APMC_OFFICER])).order_by(User.full_name).all()
    editable = insp.status in ("DRAFT", "REJECTED") and (insp.inspector_id == current_user.id)
    return render_template("quality/inspection.html", insp=insp, lot=lot, params=params, failures=failures,
                           tickets=tickets, editable=editable, grades=lot.commodity.grades.all(),
                           readings={r.parameter.code: r for r in insp.readings},
                           labs=insp.lab_tests.order_by(LabTest.id).all(), inspectors=inspectors,
                           appeals=QualityAppeal.query.filter_by(inspection_id=insp.id).all())


@bp.post("/inspections/<int:inspection_id>/approve")
@login_required
@permission_required("inspection.approve")
def approve(inspection_id):
    insp = _insp_or_404(inspection_id)
    return run(lambda: quality_service.approve(insp, current_user, request.form.get("remarks")), "Inspection approved.",
               url_for("quality.inspection", inspection_id=insp.id))[1]


@bp.post("/inspections/<int:inspection_id>/return")
@login_required
@permission_required("inspection.approve")
def send_back(inspection_id):
    insp = _insp_or_404(inspection_id)
    return run(lambda: quality_service.reject(insp, current_user, request.form.get("reason")),
               "Report returned to inspector.", url_for("quality.inspection", inspection_id=insp.id))[1]


@bp.get("/inspections/<int:inspection_id>/pdf")
@login_required
def inspection_pdf(inspection_id):
    from app.services import document_pdfs

    insp = _insp_or_404(inspection_id)
    pdf = document_pdfs.inspection_pdf(insp, current_user)
    name = f"QIR_{insp.lot.apmc.code}_{insp.report_no}.pdf"
    return _pdf(pdf, name)


def _pdf(data, name):
    resp = make_response(data)
    resp.headers["Content-Type"] = "application/pdf"
    resp.headers["Content-Disposition"] = f'inline; filename="{name}"'
    return resp


# ---------------------------------------------------------------- lab tests
@bp.post("/inspections/<int:inspection_id>/lab")
@login_required
@permission_required("inspection.perform", "inspection.approve")
def lab_request(inspection_id):
    insp = _insp_or_404(inspection_id)
    return run(lambda: quality_service.request_lab_test(insp, current_user, request.form.getlist("parameters"),
                                                        request.form.get("lab_name")),
               "Lab test requested.", url_for("quality.inspection", inspection_id=insp.id))[1]


@bp.post("/lab/<int:lab_id>/<action>")
@login_required
@permission_required("inspection.perform", "inspection.approve")
def lab_action(lab_id, action):
    lt = get_or_404(LabTest, lab_id)
    target = url_for("quality.inspection", inspection_id=lt.inspection_id)
    if action == "receive":
        return run(lambda: quality_service.receive_sample(lt, current_user), "Sample received at lab.", target)[1]
    if action == "complete":
        results = {c: request.form.get(f"result_{c}") for c in (lt.parameters or [])}
        return run(lambda: quality_service.complete_lab_test(lt, current_user, results, request.form.get("remarks")),
                   "Lab results recorded. Re-save the inspection to include them in grading.", target)[1]
    if action == "cancel":
        def cancel():
            if lt.status == "COMPLETED":
                raise ValidationError("Completed tests cannot be cancelled")
            lt.status = "CANCELLED"
        return run(cancel, "Lab test cancelled.", target)[1]
    abort(404)


# ---------------------------------------------------------------- appeals
@bp.post("/inspections/<int:inspection_id>/appeal")
@login_required
def appeal(inspection_id):
    insp = _insp_or_404(inspection_id)
    return run(lambda: quality_service.raise_appeal(insp, current_user, request.form.get("kind"), request.form.get("reason")),
               "Request submitted to APMC.", url_for("lots.detail", lot_id=insp.lot_id))[1]


@bp.post("/appeals/<int:appeal_id>/decide")
@login_required
@permission_required("inspection.approve")
def decide_appeal(appeal_id):
    ap = get_or_404(QualityAppeal, appeal_id)
    accept = request.form.get("decision") == "accept"
    new_insp = db.session.get(User, request.form.get("inspector_id", type=int) or 0)
    return run(lambda: quality_service.decide_appeal(ap, current_user, accept, request.form.get("note"), new_insp),
               "Appeal decided.", url_for("lots.detail", lot_id=ap.lot_id))[1]


# ---------------------------------------------------------------- weighbridge simulator
@bp.route("/weighbridge", methods=["GET", "POST"])
@login_required
@permission_required("inspection.perform", "inspection.approve")
def weighbridge():
    lots = ProduceLot.query.filter(ProduceLot.status.in_(["VERIFIED", "INSPECTION_SCHEDULED", "INSPECTED"])) \
        .order_by(ProduceLot.id.desc()).limit(50).all()
    if request.method == "POST":
        data = form_data(floats=("gross_kg", "tare_kg"), ints=("lot_id",))
        device = data.get("device_id") or "WB-AMT-01"
        secret = current_app.config["SECRET_KEY"]

        def go():
            if data.get("gross_kg") is None or data.get("tare_kg") is None:
                raise ValidationError("Gross and tare weights are required")
            ts = utcnow().replace(microsecond=0)
            payload = device_payload(device, data["gross_kg"], data["tare_kg"], ts.isoformat(), data.get("vehicle") or "")
            sig = sign_reading(secret, payload)
            lot = db.session.get(ProduceLot, data.get("lot_id") or 0)
            return quality_service.ingest_weighbridge(device, data["gross_kg"], data["tare_kg"], ts, data.get("vehicle"),
                                                      lot, sig)

        return run(go, lambda t: f"Weighbridge ticket {t.ticket_no} captured: net {t.net_kg} kg (signed).",
                   url_for("quality.weighbridge"))[1]
    tickets = WeighbridgeTicket.query.order_by(WeighbridgeTicket.id.desc()).limit(25).all()
    return render_template("quality/weighbridge.html", lots=lots, tickets=tickets)

"""Module 5 (UI) - Transporters, drivers and vehicles (staff registry + transporter self-service fleet)."""
from datetime import date, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Driver, Settlement, Shipment, Transporter, Vehicle
from app.models.kyc import KycIdType
from app.services import audit_service, auth_service, kyc_service, party_service
from app.utils.helpers import paginate
from app.utils.permissions import Role, permission_required, profile_required
from app.utils.web import apmc_scope, form_data, get_or_404, run

bp = Blueprint("transporters", __name__, url_prefix="/transporters")
STATUSES = ["PENDING", "APPROVED", "SUSPENDED", "REJECTED"]
VEHICLE_TYPES = ["PICKUP", "TEMPO", "TRUCK", "TRAILER", "REEFER"]
VEHICLE_DATES = ("rc_valid_to", "insurance_valid_to", "fitness_valid_to", "permit_valid_to", "puc_valid_to")


def _is_owner(t):
    return current_user.role == Role.TRANSPORTER and current_user.party is not None and current_user.party.id == t.id


def _check_access(t, manage=False):
    if _is_owner(t) and not manage:
        return
    if manage and not (current_user.can("transport.manage") or _is_owner(t)):
        abort(403)
    if not (current_user.can("transport.manage") or current_user.role in (Role.AUDITOR, Role.ADMIN) or _is_owner(t)):
        abort(403)
    if current_user.role not in (Role.ADMIN, Role.TRANSPORTER) and current_user.apmc_id and t.apmc_id != current_user.apmc_id:
        abort(403)


def _back(t):
    return url_for("transporters.my_fleet") if _is_owner(t) else url_for("transporters.detail", transporter_id=t.id)


def _doc_state(d):
    if d is None:
        return "bad"
    today = date.today()
    if d < today:
        return "bad"
    if d <= today + timedelta(days=30):
        return "warn"
    return "ok"


@bp.app_template_global("doc_state")
def doc_state(d):
    return _doc_state(d)


@bp.get("/")
@login_required
def index():
    if not (current_user.can("transport.manage") or current_user.role in (Role.AUDITOR, Role.ADMIN)):
        abort(403)
    q = apmc_scope(Transporter.query, Transporter.apmc_id)
    if request.args.get("status"):
        q = q.filter(Transporter.status == request.args["status"])
    page = paginate(q, [Transporter.name, Transporter.code, Transporter.contact_name, Transporter.mobile],
                    {"code": Transporter.code, "name": Transporter.name, "rating": Transporter.rating,
                     "trips": Transporter.trips_completed, "status": Transporter.status}, Transporter.id.desc())
    pending_drivers = Driver.query.join(Transporter).filter(Driver.status == "PENDING")
    pending_vehicles = Vehicle.query.join(Transporter).filter(Vehicle.status == "PENDING")
    if current_user.role != Role.ADMIN and current_user.apmc_id:
        pending_drivers = pending_drivers.filter(Transporter.apmc_id == current_user.apmc_id)
        pending_vehicles = pending_vehicles.filter(Transporter.apmc_id == current_user.apmc_id)
    soon = date.today() + timedelta(days=30)
    expiring = [v for v in Vehicle.query.filter(Vehicle.status == "APPROVED").all() if v.document_issues(soon)]
    expiring_d = Driver.query.filter(Driver.status == "APPROVED", Driver.dl_valid_to <= soon).all()
    return render_template("transporters/index.html", page=page, statuses=STATUSES,
                           pending_drivers=pending_drivers.all(), pending_vehicles=pending_vehicles.all(),
                           expiring=expiring, expiring_d=expiring_d)


def _fleet_context(t):
    trips = Shipment.query.filter_by(transporter_id=t.id).order_by(Shipment.id.desc()).limit(30).all()
    earned = float(db.session.query(db.func.coalesce(db.func.sum(Settlement.net_amount), 0)).filter(
        Settlement.beneficiary_type == "TRANSPORTER", Settlement.beneficiary_id == t.id,
        Settlement.status == "PAID").scalar() or 0)
    deviations = sum(s.deviation_count or 0 for s in trips)
    return dict(t=t, drivers=t.drivers.order_by(Driver.id).all(), vehicles=t.vehicles.order_by(Vehicle.id).all(),
                trips=trips, earned=earned, deviations=deviations, kyc=kyc_service.history(t),
                banks=party_service.bank_accounts("transporter", t.id), KycIdType=KycIdType,
                vehicle_types=VEHICLE_TYPES, driver_kyc={d.id: kyc_service.current(d) for d in t.drivers},
                is_owner=_is_owner(t), manage=current_user.can("transport.manage"))


@bp.get("/<int:transporter_id>")
@login_required
def detail(transporter_id):
    t = get_or_404(Transporter, transporter_id)
    _check_access(t)
    return render_template("transporters/detail.html", **_fleet_context(t))


@bp.get("/my-fleet")
@login_required
@profile_required
def my_fleet():
    if current_user.role != Role.TRANSPORTER:
        abort(403)
    return render_template("transporters/detail.html", **_fleet_context(current_user.party))


@bp.post("/<int:transporter_id>/status")
@login_required
@permission_required("transport.manage")
def set_status(transporter_id):
    t = get_or_404(Transporter, transporter_id)
    _check_access(t)
    status = request.form.get("status")
    _, resp, _ = run(lambda: party_service.set_party_status(t, status, current_user, request.form.get("reason")),
                     f"Transporter {status.lower()}.", _back(t))
    return resp


@bp.post("/drivers/<int:driver_id>/status")
@login_required
@permission_required("transport.manage")
def driver_status(driver_id):
    d = get_or_404(Driver, driver_id)
    _check_access(d.transporter)
    status = request.form.get("status")
    _, resp, _ = run(lambda: party_service.set_party_status(d, status, current_user, request.form.get("reason")),
                     f"Driver {status.lower()}.", request.referrer or _back(d.transporter))
    return resp


@bp.post("/vehicles/<int:vehicle_id>/status")
@login_required
@permission_required("transport.manage")
def vehicle_status(vehicle_id):
    v = get_or_404(Vehicle, vehicle_id)
    _check_access(v.transporter)
    status = request.form.get("status")
    _, resp, _ = run(lambda: party_service.set_party_status(v, status, current_user, request.form.get("reason")),
                     f"Vehicle {status.lower()}.", request.referrer or _back(v.transporter))
    return resp


@bp.post("/<int:transporter_id>/drivers")
@login_required
def add_driver(transporter_id):
    t = get_or_404(Transporter, transporter_id)
    _check_access(t, manage=True)
    data = form_data(dates=("dl_valid_to", "dob"))
    data.pop("user_id", None)
    _, resp, _ = run(lambda: party_service.add_driver(t, data, current_user),
                     "Driver added - pending APMC approval.", _back(t))
    return resp


@bp.post("/<int:transporter_id>/vehicles")
@login_required
def add_vehicle(transporter_id):
    t = get_or_404(Transporter, transporter_id)
    _check_access(t, manage=True)
    data = form_data(dates=VEHICLE_DATES)
    _, resp, _ = run(lambda: party_service.add_vehicle(t, data, current_user),
                     "Vehicle added - pending APMC approval.", _back(t))
    return resp


@bp.post("/vehicles/<int:vehicle_id>/documents")
@login_required
def vehicle_documents(vehicle_id):
    v = get_or_404(Vehicle, vehicle_id)
    _check_access(v.transporter, manage=True)
    data = form_data(dates=VEHICLE_DATES)

    def save():
        party_service.update_vehicle_documents(v, data, current_user)
        if v.status == "APPROVED" and v.document_issues() and not current_user.can("transport.manage"):
            pass
        return v

    _, resp, _ = run(save, "Vehicle documents updated.", _back(v.transporter))
    return resp


@bp.post("/drivers/<int:driver_id>/licence")
@login_required
def driver_licence(driver_id):
    d = get_or_404(Driver, driver_id)
    _check_access(d.transporter, manage=True)
    data = form_data(dates=("dl_valid_to",))

    def save():
        from app.services.errors import ValidationError

        if not data.get("dl_valid_to") or data["dl_valid_to"] < date.today():
            raise ValidationError("Enter a future licence validity date")
        d.dl_valid_to = data["dl_valid_to"]
        if data.get("dl_class"):
            d.dl_class = data["dl_class"]
        audit_service.log("driver_licence_renewed", "RECORD", d)

    _, resp, _ = run(save, "Driving licence validity updated.", _back(d.transporter))
    return resp


@bp.post("/<string:kind>/<int:obj_id>/availability")
@login_required
def availability(kind, obj_id):
    model = {"driver": Driver, "vehicle": Vehicle}.get(kind)
    if model is None:
        abort(404)
    obj = get_or_404(model, obj_id)
    _check_access(obj.transporter, manage=True)

    def save():
        from app.services.errors import ValidationError

        active = Shipment.query.filter(getattr(Shipment, f"{kind}_id") == obj.id,
                                       Shipment.status.in_(["ASSIGNED", "CONFIRMED", "PICKUP_VERIFIED", "DISPATCHED",
                                                            "IN_TRANSIT"])).first()
        if active and request.form.get("available") == "1":
            raise ValidationError(f"Currently assigned to {active.shipment_no}")
        party_service.set_availability(obj, request.form.get("available") == "1")
        if kind == "driver":
            obj.current_status = "AVAILABLE" if obj.available else "OFF_DUTY"
        audit_service.log(f"{kind}_availability", "RECORD", obj, remarks=str(obj.available))

    _, resp, _ = run(save, "Availability updated.", _back(obj.transporter))
    return resp


@bp.post("/drivers/<int:driver_id>/kyc")
@login_required
def driver_kyc(driver_id):
    d = get_or_404(Driver, driver_id)
    _check_access(d.transporter, manage=True)
    kv, resp, _ = run(lambda: kyc_service.verify(d, request.form.get("id_type"), request.form.get("id_value"),
                                                 current_user, consent=bool(request.form.get("consent"))),
                      redirect_to=_back(d.transporter))
    if kv is not None:
        flash(f"{d.name}: {KycIdType.LABELS[kv.id_type]} {kv.masked_value} {kv.status}. {kv.remarks or ''}",
              "success" if kv.status == "VERIFIED" else "danger")
    return resp


@bp.post("/drivers/<int:driver_id>/login")
@login_required
def driver_login(driver_id):
    """Create a driver User account and link it to the driver record (for the driver trip app)."""
    d = get_or_404(Driver, driver_id)
    _check_access(d.transporter, manage=True)
    if d.user_id:
        flash("Driver already has a login.", "warning")
        return redirect(_back(d.transporter))
    import secrets

    temp = "Drv@" + secrets.token_hex(3) + "1A"

    def create():
        u = auth_service.register({"username": request.form.get("username"), "full_name": d.name, "phone": d.mobile,
                                   "password": temp}, role=Role.DRIVER, created_by=current_user,
                                  apmc_id=d.transporter.apmc_id)
        d.user_id = u.id
        audit_service.log("driver_login_created", "SECURITY", d, remarks=u.username)
        return u

    u, resp, err = run(create)
    if err is not None:
        return resp
    flash(f"Login '{u.username}' created for {d.name}. Temporary password: {temp} (must be changed at first sign-in).",
          "success")
    return redirect(_back(d.transporter))


@bp.post("/<int:transporter_id>/kyc")
@login_required
def transporter_kyc(transporter_id):
    t = get_or_404(Transporter, transporter_id)
    _check_access(t, manage=True)
    kv, resp, _ = run(lambda: kyc_service.verify(t, request.form.get("id_type"), request.form.get("id_value"),
                                                 current_user, consent=bool(request.form.get("consent"))),
                      redirect_to=_back(t))
    if kv is not None:
        flash(f"{KycIdType.LABELS[kv.id_type]} {kv.masked_value}: {kv.status}. {kv.remarks or ''}",
              "success" if kv.status == "VERIFIED" else "danger")
    return resp

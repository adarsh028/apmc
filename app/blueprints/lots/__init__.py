"""Module 7 (UI) - produce lot registration, APMC verification, inspection scheduling."""
import hashlib
import os
import uuid

from flask import Blueprint, abort, current_app, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from app.extensions import db
from app.models import (
    Commodity,
    Farmer,
    InspectionSchedule,
    Landholding,
    ProduceLot,
    SourceLocation,
    User,
    Variety,
)
from app.models.admin import Document
from app.models.produce import LotStatus
from app.services import produce_service
from app.services.errors import ValidationError
from app.utils.helpers import allowed_file, paginate
from app.utils.ids import next_id
from app.utils.permissions import Role
from app.utils.web import form_data, get_or_404, run

bp = Blueprint("lots", __name__, url_prefix="/lots")

PACKAGING = ["JUTE_BAG", "PP_BAG", "CRATE", "BOX", "LOOSE", "BALE"]


def _can_view(lot):
    u = current_user
    if u.role == Role.FARMER:
        return u.party is not None and lot.farmer_id == u.party.id
    if u.role in Role.STAFF:
        return u.role == Role.ADMIN or not u.apmc_id or lot.apmc_id == u.apmc_id or u.role == Role.AUDITOR
    if u.role == Role.BUYER:
        return lot.status in (LotStatus.LISTED, LotStatus.SOLD, LotStatus.DISPATCHED, LotStatus.DELIVERED,
                              LotStatus.COMPLETED)
    return False


def _lot_or_404(lot_id):
    lot = get_or_404(ProduceLot, lot_id)
    if not _can_view(lot):
        abort(403)
    return lot


def _is_owner(lot):
    return current_user.role == Role.FARMER and current_user.party and lot.farmer_id == current_user.party.id


def save_upload(file, owner_type, owner_id, category, title):
    """Store an uploaded file. Uses document_service when available (other module), else local storage."""
    if not file or not file.filename:
        return None
    if not allowed_file(file.filename):
        raise ValidationError("File type not allowed")
    try:
        from app.services import document_service  # type: ignore

        fn = getattr(document_service, "upload", None)
        if fn:
            return fn(file, owner_type=owner_type, owner_id=owner_id, category=category, title=title,
                      user=current_user)
    except ImportError:
        pass
    data = file.read()
    ext = secure_filename(file.filename).rsplit(".", 1)[-1].lower()
    rel = os.path.join(owner_type, f"{uuid.uuid4().hex}.{ext}")
    full = os.path.join(current_app.config["UPLOAD_FOLDER"], rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as fh:
        fh.write(data)
    doc = Document(doc_no=next_id("document"), owner_type=owner_type, owner_id=owner_id, category=category,
                   title=title, original_filename=secure_filename(file.filename), storage_ref=rel,
                   mime_type=file.mimetype, size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                   uploaded_by_id=current_user.id)
    db.session.add(doc)
    db.session.flush()
    return doc


def _form_ctx(farmer):
    commodities = Commodity.query.filter_by(active=True).order_by(Commodity.name).all()
    varieties = {c.id: [(v.id, v.name) for v in c.varieties.filter_by(active=True)] for c in commodities}
    sources = (SourceLocation.query.filter_by(farmer_id=farmer.id, status="APPROVED").all() if farmer else [])
    lands = Landholding.query.filter_by(farmer_id=farmer.id).all() if farmer else []
    return {"commodities": commodities, "varieties": varieties, "sources": sources, "lands": lands,
            "packaging": PACKAGING, "farmer": farmer}


DATE_FIELDS = ("harvest_date", "expected_sale_date", "expected_arrival_date")


@bp.get("/")
@login_required
def index():
    q = produce_service.visible_lots_query(current_user)
    if current_user.role not in (Role.FARMER,) and current_user.role not in Role.STAFF:
        abort(403)
    status = request.args.get("status")
    if status:
        q = q.filter(ProduceLot.status == status)
    if request.args.get("commodity"):
        q = q.filter(ProduceLot.commodity_id == int(request.args["commodity"]))
    q = q.join(Farmer, Farmer.id == ProduceLot.farmer_id)
    page = paginate(q, search_fields=[ProduceLot.lot_no, Farmer.full_name, Farmer.village],
                    sort_fields={"lot_no": ProduceLot.lot_no, "created": ProduceLot.created_at,
                                 "qty": ProduceLot.declared_qty, "status": ProduceLot.status},
                    default_sort=ProduceLot.id.desc())
    counts = dict(db.session.query(ProduceLot.status, db.func.count(ProduceLot.id))
                  .filter(ProduceLot.id.in_(produce_service.visible_lots_query(current_user).with_entities(ProduceLot.id)))
                  .group_by(ProduceLot.status).all())
    return render_template("lots/index.html", page=page, counts=counts, statuses=LotStatus.ALL,
                           commodities=Commodity.query.order_by(Commodity.name).all())


@bp.get("/varieties/<int:commodity_id>")
@login_required
def varieties(commodity_id):
    return jsonify([{"id": v.id, "name": v.name} for v in Variety.query.filter_by(commodity_id=commodity_id, active=True)])


@bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    farmer = None
    if current_user.role == Role.FARMER:
        farmer = current_user.party
        if farmer is None:
            return redirect(url_for("auth.onboarding"))
    elif current_user.can("lot.register"):
        fid = request.values.get("farmer_id", type=int)
        farmer = db.session.get(Farmer, fid) if fid else None
    else:
        abort(403)
    farmers = []
    if current_user.role != Role.FARMER:
        fq = Farmer.query.filter_by(status="APPROVED")
        if current_user.apmc_id and current_user.role != Role.ADMIN:
            fq = fq.filter(Farmer.apmc_id == current_user.apmc_id)
        farmers = fq.order_by(Farmer.full_name).all()
    if request.method == "POST" and farmer is not None and request.form.get("commodity_id"):
        data = form_data(dates=DATE_FIELDS, floats=("source_lat", "source_lng", "expected_price"),
                         ints=("bags_count", "landholding_id", "source_location_id", "commodity_id", "variety_id"))
        submit = request.form.get("action") == "submit"

        def create():
            lot = produce_service.create_lot(farmer, data, current_user, submit=submit)
            for f in request.files.getlist("photos"):
                save_upload(f, "lot", lot.id, "LOT_PHOTO", f"Produce photo {lot.lot_no}")
            return lot

        lot, resp, err = run(create, lambda r: f"Lot {r.lot_no} {'submitted for verification' if submit else 'saved as draft'}.",
                             lambda r: url_for("lots.detail", lot_id=r.id))
        if err is not None:
            return render_template("lots/form.html", data=data, errors=err.details, farmers=farmers, lot=None,
                                   **_form_ctx(farmer)), 422
        return resp
    return render_template("lots/form.html", data={}, errors={}, farmers=farmers, lot=None, **_form_ctx(farmer))


@bp.route("/<int:lot_id>/edit", methods=["GET", "POST"])
@login_required
def edit(lot_id):
    lot = _lot_or_404(lot_id)
    if not (_is_owner(lot) or current_user.can("lot.register")):
        abort(403)
    if request.method == "POST":
        data = form_data(dates=DATE_FIELDS, floats=("source_lat", "source_lng", "expected_price"),
                         ints=("bags_count", "landholding_id", "source_location_id", "commodity_id", "variety_id"))

        def save():
            produce_service.update_lot(lot, data, current_user)
            for f in request.files.getlist("photos"):
                save_upload(f, "lot", lot.id, "LOT_PHOTO", f"Produce photo {lot.lot_no}")
            if request.form.get("action") == "submit":
                produce_service.submit_lot(lot, current_user)
            return lot

        _, resp, err = run(save, "Lot updated.", url_for("lots.detail", lot_id=lot.id))
        if err is not None:
            return render_template("lots/form.html", data=data, errors=err.details, farmers=[], lot=lot,
                                   **_form_ctx(lot.farmer)), 422
        return resp
    return render_template("lots/form.html", data=lot.to_dict(), errors={}, farmers=[], lot=lot, **_form_ctx(lot.farmer))


@bp.get("/<int:lot_id>")
@login_required
def detail(lot_id):
    lot = _lot_or_404(lot_id)
    inspectors = []
    if current_user.can("lot.verify"):
        iq = User.query.filter(User.role.in_([Role.INSPECTOR, Role.APMC_OFFICER]), User.is_active_flag.is_(True))
        if lot.apmc_id:
            iq = iq.filter((User.apmc_id == lot.apmc_id) | (User.apmc_id.is_(None)))
        inspectors = iq.order_by(User.full_name).all()
    photos = Document.query.filter_by(owner_type="lot", owner_id=lot.id).all()
    from app.models.quality import QualityAppeal

    appeals = QualityAppeal.query.filter_by(lot_id=lot.id).order_by(QualityAppeal.id.desc()).all()
    from app.models.sale import SaleOrder

    order = SaleOrder.query.filter(SaleOrder.lot_id == lot.id, SaleOrder.status != "CANCELLED").first()
    return render_template("lots/detail.html", lot=lot, inspectors=inspectors, photos=photos, appeals=appeals,
                           order=order, checklist=produce_service.VERIFICATION_CHECKLIST, is_owner=_is_owner(lot),
                           schedules=lot.schedules.order_by(InspectionSchedule.id.desc()).all(),
                           history=lot.history.all(), seals=lot.seals.all(), auctions=lot.auctions.all(),
                           inspections=lot.inspections.all())


@bp.post("/<int:lot_id>/submit")
@login_required
def submit(lot_id):
    lot = _lot_or_404(lot_id)
    if not (_is_owner(lot) or current_user.can("lot.register")):
        abort(403)
    return run(lambda: produce_service.submit_lot(lot, current_user), "Lot submitted for APMC verification.",
               url_for("lots.detail", lot_id=lot.id))[1]


@bp.post("/<int:lot_id>/verify")
@login_required
def verify(lot_id):
    lot = _lot_or_404(lot_id)
    checklist = {k: bool(request.form.get(k)) for k, _ in produce_service.VERIFICATION_CHECKLIST}
    return run(lambda: produce_service.verify_lot(lot, current_user, checklist, request.form.get("remarks")),
               "Lot verified.", url_for("lots.detail", lot_id=lot.id))[1]


@bp.post("/<int:lot_id>/reject")
@login_required
def reject(lot_id):
    lot = _lot_or_404(lot_id)
    return run(lambda: produce_service.reject_lot(lot, current_user, request.form.get("reason")), "Lot rejected.",
               url_for("lots.detail", lot_id=lot.id))[1]


@bp.post("/<int:lot_id>/withdraw")
@login_required
def withdraw(lot_id):
    lot = _lot_or_404(lot_id)
    if not (_is_owner(lot) or current_user.can("lot.verify")):
        abort(403)
    return run(lambda: produce_service.withdraw_lot(lot, current_user, request.form.get("reason")), "Lot withdrawn.",
               url_for("lots.detail", lot_id=lot.id))[1]


@bp.post("/<int:lot_id>/schedule")
@login_required
def schedule(lot_id):
    lot = _lot_or_404(lot_id)
    if not current_user.can("lot.verify"):
        abort(403)
    data = form_data(datetimes=("scheduled_at",), ints=("inspector_id",))
    inspector = db.session.get(User, data.get("inspector_id") or 0)

    def go():
        if inspector is None:
            raise ValidationError("Select an inspector")
        return produce_service.schedule_inspection(lot, inspector, data.get("scheduled_at"), current_user,
                                                   data.get("mode") or "PHYSICAL", data.get("notes"))

    return run(go, "Inspection scheduled.", url_for("lots.detail", lot_id=lot.id))[1]


@bp.post("/<int:lot_id>/photos")
@login_required
def photos(lot_id):
    lot = _lot_or_404(lot_id)
    if not (_is_owner(lot) or current_user.can("lot.verify") or current_user.can("inspection.perform")):
        abort(403)

    def go():
        n = 0
        for f in request.files.getlist("photos"):
            if save_upload(f, "lot", lot.id, "LOT_PHOTO", f"Produce photo {lot.lot_no}"):
                n += 1
        if not n:
            raise ValidationError("Choose at least one file")
        return n

    return run(go, lambda n: f"{n} file(s) uploaded.", url_for("lots.detail", lot_id=lot.id))[1]


@bp.get("/photo/<int:doc_id>")
@login_required
def photo(doc_id):
    from flask import send_from_directory

    doc = get_or_404(Document, doc_id)
    if doc.owner_type != "lot":
        abort(404)
    _lot_or_404(doc.owner_id)
    return send_from_directory(current_app.config["UPLOAD_FOLDER"], doc.storage_ref)

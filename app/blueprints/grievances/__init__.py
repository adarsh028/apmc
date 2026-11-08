"""Module 20 (UI) - Grievance & dispute management."""
import os
import uuid

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models.admin import Document
from app.models.governance import Grievance, GrievanceNote
from app.models.identity import User
from app.services import audit_service, grievance_service
from app.services.errors import ValidationError
from app.utils.helpers import allowed_file, paginate, parse_datetime, to_decimal, utcnow
from app.utils.web import get_or_404, run

bp = Blueprint("grievances", __name__, url_prefix="/grievances")


def _run(fn, success=None, redirect_to=None, error_redirect=None):
    """run() whose errors return to the same page (POST-only endpoints have no GET fallback)."""
    if error_redirect is None and isinstance(redirect_to, str):
        error_redirect = redirect_to
    return run(fn, success, redirect_to, error_redirect)


def _load(gid):
    g = get_or_404(Grievance, gid)
    if g.complainant_id != current_user.id and not current_user.can("grievance.manage"):
        abort(403)
    return g


def _related_options(user):
    """Lots / orders / shipments the user may file about: [(value, label)] with value 'type:id:ref'."""
    from app.models.produce import ProduceLot
    from app.models.sale import SaleOrder
    from app.services import sale_service, shipment_service

    opts = []
    party = user.party
    if user.role == "farmer" and party:
        opts += [(f"lot:{lot.id}:{lot.lot_no}", f"Lot {lot.lot_no} · {lot.commodity.name}")
                 for lot in ProduceLot.query.filter_by(farmer_id=party.id).order_by(ProduceLot.id.desc()).limit(30)]
    if user.role in ("farmer", "buyer", "transporter") or user.can("grievance.manage"):
        q = sale_service.visible_orders_query(user).order_by(SaleOrder.id.desc()).limit(30)
        opts += [(f"order:{o.id}:{o.order_no}", f"Order {o.order_no} · {o.commodity.name}") for o in q]
    if user.role in ("farmer", "buyer", "transporter", "driver") or user.can("grievance.manage"):
        from app.models.shipment import Shipment

        q = shipment_service.visible_shipments_query(user).order_by(Shipment.id.desc()).limit(30)
        opts += [(f"shipment:{s.id}:{s.shipment_no}", f"Shipment {s.shipment_no}") for s in q]
    return opts


def _save_evidence(file, g):
    from app.utils.crypto import sha256_hex
    from app.utils.ids import next_id

    if not file or not file.filename:
        return None
    if not allowed_file(file.filename):
        raise ValidationError("File type not allowed")
    data = file.read()
    folder = os.path.join(current_app.config["UPLOAD_FOLDER"], "grievances")
    os.makedirs(folder, exist_ok=True)
    ext = file.filename.rsplit(".", 1)[1].lower()
    fname = f"{g.grievance_no}_{uuid.uuid4().hex[:8]}.{ext}"
    with open(os.path.join(folder, fname), "wb") as fh:
        fh.write(data)
    doc = Document(doc_no=next_id("document", utcnow().strftime("%Y")), owner_type="grievance", owner_id=g.id,
                   category="EVIDENCE", title=f"Evidence - {file.filename[:100]}", original_filename=file.filename[:255],
                   storage_ref=f"grievances/{fname}", mime_type=file.mimetype, size_bytes=len(data),
                   sha256=sha256_hex(data), uploaded_by_id=current_user.id, visibility="APMC")
    db.session.add(doc)
    db.session.flush()
    audit_service.log("grievance_evidence_uploaded", "RECORD", doc, remarks=g.grievance_no)
    return doc


@bp.get("/")
@login_required
def index():
    q = grievance_service.visible_query(current_user)
    for f in ("status", "category", "priority"):
        if request.args.get(f):
            q = q.filter(getattr(Grievance, f) == request.args[f])
    if request.args.get("mine") and current_user.can("grievance.manage"):
        q = q.filter(Grievance.assigned_officer_id == current_user.id)
    if request.args.get("breached"):
        q = q.filter(Grievance.sla_breached.is_(True))
    page = paginate(q, search_fields=[Grievance.grievance_no, Grievance.subject, Grievance.related_ref],
                    sort_fields={"created": Grievance.created_at, "sla": Grievance.sla_due_at,
                                 "priority": Grievance.priority},
                    default_sort=Grievance.id.desc())
    analytics = grievance_service.analytics(current_user.apmc_id if current_user.role != "admin" else None) \
        if current_user.can("grievance.manage") else None
    return render_template("grievances/index.html", page=page, analytics=analytics, now=utcnow(),
                           categories=grievance_service.CATEGORIES, priorities=grievance_service.PRIORITIES,
                           statuses=list(grievance_service.FLOW.keys()))


@bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    options = _related_options(current_user)
    if request.method == "POST":
        rel = request.form.get("related") or ""
        rtype = rid = rref = None
        if rel:
            parts = rel.split(":", 2)
            if len(parts) != 3 or rel not in [o[0] for o in options]:
                flash("Invalid related record", "danger")
                return redirect(request.url)
            rtype, rid, rref = parts[0], int(parts[1]), parts[2]

        def file_it():
            g = grievance_service.file(current_user, request.form.get("category"), request.form.get("subject"),
                                       request.form.get("description"), rtype, rid, rref,
                                       request.form.get("priority") or "MEDIUM")
            for f in request.files.getlist("evidence"):
                _save_evidence(f, g)
            return g

        g, resp, err = _run(file_it, lambda x: f"Grievance {x.grievance_no} registered.",
                           lambda x: url_for("grievances.detail", grievance_id=x.id))
        return resp
    preset = request.args.get("related")
    return render_template("grievances/new.html", options=options, categories=grievance_service.CATEGORIES,
                           priorities=grievance_service.PRIORITIES, preset=preset,
                           preset_category=request.args.get("category"))


@bp.get("/<int:grievance_id>")
@login_required
def detail(grievance_id):
    g = _load(grievance_id)
    staff = current_user.can("grievance.manage")
    notes = g.notes.all() if staff else g.notes.filter(GrievanceNote.internal.is_(False)).all()
    officers = User.query.filter(User.role.in_(["apmc_officer", "admin"]), User.is_active_flag.is_(True)).all() \
        if staff else []
    docs = Document.query.filter_by(owner_type="grievance", owner_id=g.id).order_by(Document.id).all()
    shipment = delivery = None
    if g.related_type == "shipment" and g.related_id:
        from app.models.shipment import Shipment

        shipment = db.session.get(Shipment, g.related_id)
        delivery = shipment.delivery if shipment else None
    hearings = [n for n in notes if n.note_type == "HEARING"]
    return render_template("grievances/detail.html", g=g, notes=notes, staff=staff, officers=officers, docs=docs,
                           flow=grievance_service.FLOW.get(g.status, []), resolutions=grievance_service.RESOLUTIONS,
                           shipment=shipment, delivery=delivery, hearings=hearings, now=utcnow())


@bp.post("/<int:grievance_id>/action")
@login_required
def action(grievance_id):
    g = _load(grievance_id)
    act = request.form.get("act")
    f = request.form
    back = url_for("grievances.detail", grievance_id=g.id)
    ops = {
        "note": (lambda: grievance_service.add_note(g, current_user, f.get("content"), bool(f.get("internal"))), "Note added."),
        "assign": (lambda: grievance_service.assign(g, current_user, get_or_404(User, f.get("assignee_id", type=int))),
                   "Grievance assigned."),
        "hearing": (lambda: grievance_service.schedule_hearing(g, current_user, parse_datetime(f.get("hearing_at")),
                                                               f.get("attendees"), f.get("agenda")), "Hearing scheduled."),
        "decide": (lambda: grievance_service.decide(g, current_user, f.get("resolution"), f.get("decision"),
                                                    to_decimal(f.get("compensation"))), "Decision recorded."),
        "reject": (lambda: grievance_service.reject(g, current_user, f.get("reason")), "Grievance rejected."),
        "close": (lambda: grievance_service.close(g, current_user, f.get("satisfaction", type=int)), "Grievance closed."),
        "appeal": (lambda: grievance_service.appeal(g, current_user, f.get("reason")), "Appeal filed."),
        "decide_appeal": (lambda: grievance_service.decide_appeal(g, current_user, f.get("uphold") == "1",
                                                                  f.get("decision")), "Appeal decided."),
        "evidence": (lambda: [_save_evidence(x, g) for x in request.files.getlist("evidence")] or True, "Evidence uploaded."),
    }
    if act not in ops:
        abort(400)
    fn, msg = ops[act]
    _, resp, _ = _run(fn, msg, back)
    return resp


@bp.get("/<int:grievance_id>/evidence/<int:doc_id>")
@login_required
def evidence(grievance_id, doc_id):
    g = _load(grievance_id)
    doc = get_or_404(Document, doc_id)
    if doc.owner_type != "grievance" or doc.owner_id != g.id:
        abort(404)
    path = os.path.join(current_app.config["UPLOAD_FOLDER"], doc.storage_ref)
    if not os.path.exists(path):
        abort(404)
    audit_service.log("document_viewed", "DATA_ACCESS", doc)
    db.session.commit()
    return send_file(path, mimetype=doc.mime_type, download_name=doc.original_filename)

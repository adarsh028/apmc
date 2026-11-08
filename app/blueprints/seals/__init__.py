"""Module 9 (UI) - digital produce seals: generation, labels, activation, scanning, suspension, revocation."""
import json

from flask import Blueprint, abort, make_response, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import ProduceLot, SaleOrder
from app.models.seal import Seal, SealScan, SealStatus
from app.services import ledger_service, lifecycle, seal_service
from app.services.errors import PermissionDenied
from app.utils.helpers import paginate
from app.utils.permissions import Role, permission_required
from app.utils.web import form_data, get_or_404, run

bp = Blueprint("seals", __name__, url_prefix="/seals")


def _visible_query():
    u = current_user
    q = Seal.query
    party = u.party
    if u.role == Role.FARMER:
        return q.filter(Seal.farmer_id == (party.id if party else -1))
    if u.role == Role.BUYER:
        ids = db.session.query(SaleOrder.seal_id).filter(SaleOrder.buyer_id == (party.id if party else -1))
        return q.filter((Seal.id.in_(ids)) | (Seal.status == SealStatus.LISTED))
    if u.role in (Role.TRANSPORTER, Role.DRIVER):
        from app.models.shipment import Shipment

        col = Shipment.transporter_id if u.role == Role.TRANSPORTER else Shipment.driver_id
        ids = db.session.query(Shipment.seal_id).filter(col == (party.id if party else -1))
        return q.filter(Seal.id.in_(ids))
    if u.role != Role.ADMIN and u.apmc_id and u.role != Role.AUDITOR:
        return q.filter(Seal.apmc_id == u.apmc_id)
    return q


def _seal_or_404(seal_id):
    s = Seal.query.filter_by(seal_id=seal_id).first()
    if s is None:
        abort(404)
    if not _visible_query().filter(Seal.id == s.id).first():
        abort(403)
    return s


@bp.get("/")
@login_required
def index():
    q = _visible_query().join(ProduceLot, ProduceLot.id == Seal.lot_id)
    if request.args.get("status"):
        q = q.filter(Seal.status == request.args["status"])
    if request.args.get("encoding"):
        q = q.filter(Seal.encoding == request.args["encoding"])
    page = paginate(q, search_fields=[Seal.seal_id, Seal.uid_code, Seal.tag_id, ProduceLot.lot_no],
                    sort_fields={"seal": Seal.seal_id, "created": Seal.created_at, "status": Seal.status},
                    default_sort=Seal.id.desc())
    return render_template("seals/index.html", page=page, statuses=SealStatus.ALL)


@bp.get("/<seal_id>")
@login_required
def detail(seal_id):
    seal = _seal_or_404(seal_id)
    integ = seal_service.integrity(seal)
    staff = current_user.can("seal.issue") or current_user.can("seal.revoke")
    targets = []
    if staff:
        for t in lifecycle.allowed_targets(seal):
            targets.append((t, lifecycle.check(seal, t, {"note": "preview"})))
    nxt = None
    if seal.status in SealStatus.FLOW and seal.status != SealStatus.COMPLETED:
        nxt_status = SealStatus.FLOW[SealStatus.FLOW.index(seal.status) + 1]
        nxt = (nxt_status, lifecycle.check(seal, nxt_status, {"note": "preview"}))
    return render_template("seals/detail.html", seal=seal, integ=integ, payload=json.loads(seal.payload_json),
                           events=seal.events.all(), scans=seal.scans.limit(50).all(),
                           ledger=ledger_service.entries_for(seal.seal_id), targets=targets, nxt=nxt, staff=staff,
                           verify_url=seal_service.verify_url(seal),
                           successors=Seal.query.filter_by(previous_seal_id=seal.id).all())


@bp.post("/generate/<int:lot_id>")
@login_required
@permission_required("seal.issue")
def generate(lot_id):
    lot = get_or_404(ProduceLot, lot_id)
    data = form_data()
    return run(lambda: seal_service.generate(lot, lot.latest_inspection, current_user, data.get("encoding") or "QR",
                                             data.get("tag_id")),
               lambda s: f"Digital seal {s.seal_id} generated. Print & attach labels, then verify and activate.",
               lambda s: url_for("seals.detail", seal_id=s.seal_id))[1]


@bp.post("/<seal_id>/attach")
@login_required
@permission_required("seal.issue")
def attach(seal_id):
    seal = _seal_or_404(seal_id)
    data = form_data(floats=("lat", "lng"), ints=("labels",))
    return run(lambda: seal_service.attach(seal, current_user, data.get("lat"), data.get("lng"), data.get("labels") or 1,
                                           data.get("note")),
               "Physical attachment recorded.", url_for("seals.detail", seal_id=seal.seal_id))[1]


@bp.post("/<seal_id>/transition")
@login_required
def transition(seal_id):
    seal = _seal_or_404(seal_id)
    target = request.form.get("target")
    manual = {SealStatus.VERIFIED, SealStatus.ACTIVE, SealStatus.SUSPENDED, SealStatus.REVOKED}
    if seal.status == SealStatus.SUSPENDED and target == seal.status_before_suspension:
        if not current_user.can("seal.revoke"):
            abort(403)
        manual.add(target)
    if target not in manual:
        abort(400)
    data = form_data(floats=("lat", "lng"))

    def go():
        if seal.status == SealStatus.SUSPENDED and target == seal.status_before_suspension:
            return lifecycle.transition(seal, target, current_user, note=data.get("reason") or "Reinstated",
                                        lat=data.get("lat"), lng=data.get("lng"), system=True)
        return lifecycle.transition(seal, target, current_user, note=data.get("reason"), lat=data.get("lat"),
                                    lng=data.get("lng"))

    return run(go, f"Seal moved to {target.replace('_', ' ').title()}.", url_for("seals.detail", seal_id=seal.seal_id))[1]


@bp.post("/<seal_id>/reissue")
@login_required
@permission_required("seal.revoke")
def reissue(seal_id):
    seal = _seal_or_404(seal_id)
    data = form_data()
    return run(lambda: seal_service.reissue(seal, current_user, data.get("reason") or "", data.get("encoding"),
                                            data.get("tag_id")),
               lambda s: f"Seal reissued as {s.seal_id}.", lambda s: url_for("seals.detail", seal_id=s.seal_id))[1]


@bp.post("/<seal_id>/repack")
@login_required
def repack(seal_id):
    seal = _seal_or_404(seal_id)
    data = form_data(floats=("lat", "lng"))
    return run(lambda: seal_service.record_repack(seal, current_user, data.get("reason"), data.get("lat"), data.get("lng")),
               "Opening / repacking authorised and recorded.", url_for("seals.detail", seal_id=seal.seal_id))[1]


@bp.get("/<seal_id>/labels")
@login_required
def labels(seal_id):
    seal = _seal_or_404(seal_id)
    if current_user.role not in Role.STAFF and current_user.role != Role.FARMER:
        abort(403)
    n = max(1, min(request.args.get("n", type=int) or (seal.lot.bags_count or 6), 120))
    return render_template("seals/labels.html", seal=seal, n=n, verify_url=seal_service.verify_url(seal))


@bp.get("/<seal_id>/labels.pdf")
@login_required
def labels_pdf(seal_id):
    from app.services import document_pdfs

    seal = _seal_or_404(seal_id)
    if current_user.role not in Role.STAFF and current_user.role != Role.FARMER:
        abort(403)
    n = max(1, min(request.args.get("n", type=int) or 6, 60))
    resp = make_response(document_pdfs.seal_labels_pdf(seal, n, current_user))
    resp.headers["Content-Type"] = "application/pdf"
    resp.headers["Content-Disposition"] = f'inline; filename="SEAL_LABELS_{seal.seal_id}.pdf"'
    if seal.labels_printed is None or seal.labels_printed < n:
        seal.labels_printed = n
        db.session.commit()
    return resp


@bp.route("/scan", methods=["GET", "POST"])
@login_required
def scan():
    allowed = current_user.can("seal.scan") or current_user.role in (Role.BUYER, Role.FARMER) or \
        current_user.role in Role.STAFF
    if not allowed:
        raise PermissionDenied("Not authorised to scan seals")
    code = (request.values.get("code") or "").strip()
    result = None
    if code:
        data = form_data(floats=("lat", "lng")) if request.method == "POST" else {}
        method = (data.get("method") if data else None) or ("RFID" if request.values.get("method") == "RFID" else "QR")
        presented = None
        if "?h=" in code:
            presented = code.split("?h=", 1)[1][:64]
        seal, sc = seal_service.scan(code, "VERIFY", current_user, method, data.get("lat"), data.get("lng"),
                                     data.get("location_label"), presented)
        db.session.commit()
        visible = seal is not None and _visible_query().filter(Seal.id == seal.id).first() is not None
        result = {"seal": seal, "scan": sc, "visible": visible}
    recent = SealScan.query.filter_by(scanned_by_id=current_user.id).order_by(SealScan.id.desc()).limit(10).all()
    return render_template("seals/scan.html", code=code, result=result, recent=recent)

"""Module 23 (UI) - Document management."""
import io

from flask import Blueprint, abort, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Document, DocumentAccess, User
from app.services import document_service
from app.utils.helpers import paginate
from app.utils.permissions import Role
from app.utils.web import form_data, get_or_404, run

bp = Blueprint("documents", __name__, url_prefix="/documents")


def _doc(doc_id):
    d = get_or_404(Document, doc_id)
    if not document_service.can_view(current_user, d):
        abort(403)
    return d


def _default_owner():
    p = current_user.party
    if p is not None and current_user.role in ("farmer", "buyer", "transporter", "driver"):
        return current_user.role, p.id
    return "user", current_user.id


@bp.get("/")
@login_required
def index():
    q = document_service.visible_query(current_user)
    scope = request.args.get("scope", "mine" if current_user.role not in Role.STAFF else "all")
    if scope == "mine":
        ot, oid = _default_owner()
        q = q.filter((Document.uploaded_by_id == current_user.id) | ((Document.owner_type == ot) & (Document.owner_id == oid)))
    if request.args.get("archived") != "1":
        q = q.filter(Document.archived.is_(False))
    if request.args.get("all_versions") != "1":
        q = q.filter(Document.is_latest.is_(True))
    for f in ("category", "owner_type", "verification_status"):
        if request.args.get(f):
            q = q.filter(getattr(Document, f) == request.args[f])
    if request.args.get("expiring") == "1":
        from datetime import date, timedelta

        q = q.filter(Document.expires_on.isnot(None), Document.expires_on <= date.today() + timedelta(days=30))
    page = paginate(q, [Document.title, Document.doc_no, Document.original_filename, Document.sha256],
                    {"created": Document.created_at, "title": Document.title, "expires": Document.expires_on,
                     "category": Document.category}, Document.id.desc())
    ot, oid = _default_owner()
    return render_template("documents/index.html", page=page, scope=scope, categories=document_service.CATEGORIES,
                           owner_types=document_service.OWNER_TYPES, visibility=document_service.VISIBILITY,
                           default_owner_type=ot, default_owner_id=oid,
                           staff=current_user.role in Role.STAFF)


@bp.post("/upload")
@login_required
def upload():
    data = form_data(dates=("expires_on", "issued_on"), ints=("owner_id",))
    owner_type, owner_id = _default_owner()
    if current_user.role in Role.STAFF and data.get("owner_type"):
        owner_type, owner_id = data["owner_type"], data.get("owner_id") or owner_id
    _, resp, _ = run(lambda: document_service.upload(request.files.get("file"), owner_type, owner_id,
                                                     data.get("category"), data.get("title"), current_user,
                                                     data.get("expires_on"), data.get("issued_on"),
                                                     data.get("visibility") or "PRIVATE",
                                                     signature=data.get("signature"), signer=data.get("signer")),
                     lambda d: f"Uploaded {d.doc_no} (SHA-256 {d.sha256[:12]}…).",
                     request.form.get("next") or url_for("documents.index"))
    return resp


@bp.get("/<int:doc_id>")
@login_required
def detail(doc_id):
    d = _doc(doc_id)
    access = DocumentAccess.query.filter_by(document_id=d.id).all()
    users = {a.user_id: db.session.get(User, a.user_id) for a in access if a.user_id}
    return render_template("documents/detail.html", d=d, versions=document_service.versions(d), access=access,
                           users=users, integrity=document_service.integrity_ok(d),
                           sig=document_service.check_signature(d), roles=Role.ALL,
                           can_manage=current_user.can("document.verify") or d.uploaded_by_id == current_user.id)


@bp.get("/<int:doc_id>/download")
@login_required
def download(doc_id):
    d = get_or_404(Document, doc_id)
    from app.services.errors import ServiceError

    try:
        data = document_service.read_for_download(d, current_user)
        db.session.commit()
    except ServiceError:
        db.session.commit()  # persist denial audit
        raise
    return send_file(io.BytesIO(data), mimetype=d.mime_type or "application/octet-stream",
                     as_attachment=request.args.get("inline") != "1", download_name=d.original_filename)


@bp.post("/<int:doc_id>/version")
@login_required
def new_version(doc_id):
    d = _doc(doc_id)
    if not (current_user.can("document.verify") or d.uploaded_by_id == current_user.id or
            document_service._owns(current_user, d)):
        abort(403)
    data = form_data(dates=("expires_on", "issued_on"))
    from flask import redirect

    n, resp, err = run(lambda: document_service.upload(request.files.get("file"), d.owner_type, d.owner_id, d.category,
                                                       data.get("title") or d.title, current_user,
                                                       data.get("expires_on") or d.expires_on, data.get("issued_on"),
                                                       d.visibility, parent=d),
                       lambda n: f"Version {n.version} uploaded.")
    if err is not None:
        return resp
    return redirect(url_for("documents.detail", doc_id=n.id))


@bp.post("/<int:doc_id>/verify")
@login_required
def verify(doc_id):
    d = _doc(doc_id)
    approve = request.form.get("decision") == "approve"
    _, resp, _ = run(lambda: document_service.verify(d, current_user, approve, request.form.get("reason")),
                     "Verification recorded.", url_for("documents.detail", doc_id=d.id))
    return resp


@bp.post("/<int:doc_id>/sign")
@login_required
def sign(doc_id):
    d = _doc(doc_id)
    _, resp, _ = run(lambda: document_service.sign_document(d, current_user), "Document digitally signed by APMC.",
                     url_for("documents.detail", doc_id=d.id))
    return resp


@bp.post("/<int:doc_id>/archive")
@login_required
def archive(doc_id):
    d = _doc(doc_id)
    flag = request.form.get("archived", "1") == "1"
    _, resp, _ = run(lambda: document_service.set_archived(d, current_user, flag),
                     "Archived." if flag else "Restored.", url_for("documents.detail", doc_id=d.id))
    return resp


@bp.post("/<int:doc_id>/access")
@login_required
def grant(doc_id):
    d = _doc(doc_id)
    uid = None
    if request.form.get("username"):
        u = User.query.filter_by(username=request.form["username"].strip()).first()
        if u is None:
            from flask import flash, redirect

            flash("User not found", "danger")
            return redirect(url_for("documents.detail", doc_id=d.id))
        uid = u.id
    _, resp, _ = run(lambda: document_service.grant_access(d, current_user, uid, request.form.get("role") or None),
                     "Access granted.", url_for("documents.detail", doc_id=d.id))
    return resp


@bp.post("/access/<int:access_id>/revoke")
@login_required
def revoke(access_id):
    a = get_or_404(DocumentAccess, access_id)
    doc_id = a.document_id
    _, resp, _ = run(lambda: document_service.revoke_access(a, current_user), "Access revoked.",
                     url_for("documents.detail", doc_id=doc_id))
    return resp

"""Module 23 - Document management: upload, checksum, storage backend, versioning, verification,
expiry, access permissions, detached digital signatures, archive & retention."""
import os
import uuid
from abc import ABC, abstractmethod
from datetime import date, timedelta

from flask import current_app
from werkzeug.utils import secure_filename

from app.extensions import db
from app.models.admin import Document, DocumentAccess
from app.services import audit_service, notification_service
from app.services.errors import NotFound, PermissionDenied, ValidationError
from app.utils.crypto import sha256_hex, verify_signature
from app.utils.helpers import utcnow
from app.utils.ids import next_id
from app.utils.permissions import Role

CATEGORIES = [
    "IDENTITY", "LAND_RECORD", "BANK_PROOF", "TRADER_LICENCE", "GST_CERTIFICATE", "DRIVING_LICENCE",
    "VEHICLE_RC", "INSURANCE", "FITNESS_CERTIFICATE", "PERMIT", "PRODUCE_PHOTO", "INSPECTION_PHOTO",
    "LAB_CERTIFICATE", "QUALITY_CERTIFICATE", "CONTRACT", "INVOICE", "RECEIPT", "DELIVERY_PHOTO",
    "GRIEVANCE_EVIDENCE", "LEGAL", "REPORT", "OTHER",
]
OWNER_TYPES = ["farmer", "buyer", "transporter", "driver", "vehicle", "lot", "inspection", "order", "shipment",
               "delivery", "grievance", "apmc", "user", "compliance"]
VISIBILITY = ["PRIVATE", "APMC", "PUBLIC"]
MIME = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "webp": "image/webp", "csv": "text/csv", "txt": "text/plain",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


# ---------------------------------------------------------------- storage backends
class StorageBackend(ABC):
    name = "base"

    @abstractmethod
    def put(self, data: bytes, filename: str) -> str: ...

    @abstractmethod
    def get(self, ref: str) -> bytes: ...

    @abstractmethod
    def path(self, ref: str) -> str | None: ...


class LocalStorage(StorageBackend):
    """Stores files under UPLOAD_FOLDER/yyyy/mm/<uuid>_<name>. An S3/object-store backend would
    implement the same interface and return its object key as ref."""

    name = "local"

    def _root(self):
        return current_app.config["UPLOAD_FOLDER"]

    def put(self, data, filename):
        sub = utcnow().strftime("%Y/%m")
        folder = os.path.join(self._root(), sub)
        os.makedirs(folder, exist_ok=True)
        ref = f"{sub}/{uuid.uuid4().hex}_{filename}"
        with open(os.path.join(self._root(), ref), "wb") as fh:
            fh.write(data)
        return ref

    def get(self, ref):
        p = self.path(ref)
        if not p or not os.path.exists(p):
            raise NotFound("Stored file is missing")
        with open(p, "rb") as fh:
            return fh.read()

    def path(self, ref):
        root = os.path.abspath(self._root())
        p = os.path.abspath(os.path.join(root, ref))
        if not p.startswith(root):
            return None
        return p


def storage() -> StorageBackend:
    return LocalStorage()


# ---------------------------------------------------------------- upload / versions
def _ext(filename):
    return filename.rsplit(".", 1)[1].lower() if "." in filename else ""


def upload(file_storage, owner_type, owner_id, category, title, user, expires_on=None, issued_on=None,
           visibility="PRIVATE", parent=None, signature=None, signer=None, retention_years=None):
    if file_storage is None or not getattr(file_storage, "filename", ""):
        raise ValidationError("Choose a file to upload")
    fname = secure_filename(file_storage.filename) or "file"
    ext = _ext(fname)
    if ext not in current_app.config["ALLOWED_UPLOAD_EXTENSIONS"]:
        raise ValidationError(f"File type .{ext} is not allowed")
    data = file_storage.read()
    if not data:
        raise ValidationError("File is empty")
    if len(data) > current_app.config["MAX_CONTENT_LENGTH"]:
        raise ValidationError("File too large")
    if category not in CATEGORIES:
        raise ValidationError("Invalid document category")
    if owner_type not in OWNER_TYPES:
        raise ValidationError("Invalid owner type")
    if visibility not in VISIBILITY:
        raise ValidationError("Invalid visibility")
    if expires_on and issued_on and expires_on < issued_on:
        raise ValidationError("Expiry date must be after issue date")
    # magic-number sanity checks for common types
    if ext == "pdf" and not data.startswith(b"%PDF"):
        raise ValidationError("File content is not a valid PDF")
    if ext == "png" and not data.startswith(b"\x89PNG"):
        raise ValidationError("File content is not a valid PNG")
    if ext in ("jpg", "jpeg") and not data.startswith(b"\xff\xd8"):
        raise ValidationError("File content is not a valid JPEG")
    digest = sha256_hex(data)
    backend = storage()
    ref = backend.put(data, fname)
    from app.services import settings_service

    years = retention_years or int(settings_service.get("documents.retention_years"))
    doc = Document(doc_no=next_id("document", utcnow().strftime("%Y")), owner_type=owner_type, owner_id=int(owner_id),
                   category=category, title=(title or fname)[:150], original_filename=fname,
                   storage_backend=backend.name, storage_ref=ref, mime_type=MIME.get(ext, "application/octet-stream"),
                   size_bytes=len(data), sha256=digest, issued_on=issued_on, expires_on=expires_on,
                   visibility=visibility, uploaded_by_id=getattr(user, "id", None),
                   retention_until=date.today() + timedelta(days=365 * years))
    if parent is not None:
        root = parent.root_id or parent.id
        latest = Document.query.filter((Document.id == root) | (Document.root_id == root)).order_by(
            Document.version.desc()).first()
        doc.root_id = root
        doc.version = (latest.version if latest else parent.version) + 1
        doc.owner_type, doc.owner_id, doc.category = parent.owner_type, parent.owner_id, parent.category
        for d in Document.query.filter((Document.id == root) | (Document.root_id == root)):
            d.is_latest = False
    if signature:
        doc.signature, doc.signer = signature.strip(), signer
        doc.signature_valid = verify_signature(digest, signature.strip(), "apmc")
    db.session.add(doc)
    db.session.flush()
    audit_service.log("document_uploaded" if parent is None else "document_new_version", "RECORD", doc,
                      new={"sha256": digest, "version": doc.version}, user=user)
    return doc


def versions(doc):
    root = doc.root_id or doc.id
    return Document.query.filter((Document.id == root) | (Document.root_id == root)).order_by(
        Document.version.desc()).all()


def verify(doc, officer, approve, note=None):
    if not officer.can("document.verify"):
        raise PermissionDenied("Not authorised to verify documents")
    data = storage().get(doc.storage_ref)
    if sha256_hex(data) != doc.sha256:
        doc.verification_status = "REJECTED"
        doc.verification_note = "Integrity check failed: stored file checksum mismatch"
        audit_service.log("document_integrity_failed", "SECURITY", doc, result="FAILURE", user=officer)
        return doc
    if not approve and not note:
        raise ValidationError("A note is required when rejecting a document")
    doc.verification_status = "VERIFIED" if approve else "REJECTED"
    doc.verified_by_id, doc.verified_at, doc.verification_note = officer.id, utcnow(), note
    audit_service.log("document_verified" if approve else "document_rejected", "APPROVAL", doc, remarks=note,
                      user=officer)
    return doc


def integrity_ok(doc):
    try:
        return sha256_hex(storage().get(doc.storage_ref)) == doc.sha256
    except NotFound:
        return False


def sign_document(doc, officer):
    """APMC applies a detached Ed25519 signature over the file checksum."""
    from app.utils.crypto import sign

    if not officer.can("document.verify"):
        raise PermissionDenied("Not authorised")
    doc.signature, _kid = sign(doc.sha256, "apmc")
    doc.signer = f"{officer.full_name} ({officer.designation or officer.role_label})"
    doc.signature_valid = True
    audit_service.log("document_signed", "APPROVAL", doc, user=officer)
    return doc


def check_signature(doc):
    if not doc.signature:
        return None
    doc.signature_valid = verify_signature(doc.sha256, doc.signature, "apmc")
    return doc.signature_valid


def set_archived(doc, user, archived=True):
    if not (user.can("document.verify") or doc.uploaded_by_id == user.id):
        raise PermissionDenied("Not authorised")
    if not archived and doc.retention_until and doc.retention_until < date.today():
        raise ValidationError("Retention period has lapsed")
    doc.archived = archived
    audit_service.log("document_archived" if archived else "document_restored", "RECORD", doc, user=user)
    return doc


def grant_access(doc, granter, user_id=None, role=None):
    if not (granter.can("document.verify") or doc.uploaded_by_id == granter.id):
        raise PermissionDenied("Not authorised")
    if not user_id and not role:
        raise ValidationError("Choose a user or a role")
    if role and role not in Role.ALL:
        raise ValidationError("Invalid role")
    a = DocumentAccess(document_id=doc.id, user_id=user_id or None, role=role or None, granted_by_id=granter.id)
    db.session.add(a)
    audit_service.log("document_access_granted", "SECURITY", doc, remarks=f"user={user_id} role={role}", user=granter)
    return a


def revoke_access(access, user):
    doc = db.session.get(Document, access.document_id)
    if not (user.can("document.verify") or (doc and doc.uploaded_by_id == user.id)):
        raise PermissionDenied("Not authorised")
    db.session.delete(access)
    audit_service.log("document_access_revoked", "SECURITY", doc, user=user)


def _owns(user, doc):
    if doc.uploaded_by_id == user.id:
        return True
    p = user.party
    if p is not None and doc.owner_type == user.role and doc.owner_id == p.id:
        return True
    return doc.owner_type == "user" and doc.owner_id == user.id


def can_view(user, doc):
    if user is None or not user.is_authenticated:
        return doc.visibility == "PUBLIC"
    if user.role == Role.ADMIN or doc.visibility == "PUBLIC" or _owns(user, doc):
        return True
    if doc.visibility == "APMC" and user.role in Role.STAFF:
        return True
    if user.can("document.verify") and user.role in Role.STAFF:
        return True
    return DocumentAccess.query.filter(DocumentAccess.document_id == doc.id, DocumentAccess.can_view.is_(True),
                                       (DocumentAccess.user_id == user.id) | (DocumentAccess.role == user.role)
                                       ).first() is not None


def read_for_download(doc, user):
    if not can_view(user, doc):
        audit_service.log("document_download_denied", "DATA_ACCESS", doc, result="DENIED", user=user)
        raise PermissionDenied("You do not have access to this document")
    data = storage().get(doc.storage_ref)
    if sha256_hex(data) != doc.sha256:
        audit_service.log("document_integrity_failed", "SECURITY", doc, result="FAILURE", user=user)
        raise ValidationError("Document failed integrity check and cannot be served")
    audit_service.log("document_downloaded", "DATA_ACCESS", doc, user=user)
    return data


def visible_query(user):
    q = Document.query
    if user.role == Role.ADMIN or (user.role in Role.STAFF and user.can("document.verify")):
        return q
    p = user.party
    conds = [Document.uploaded_by_id == user.id, Document.visibility == "PUBLIC",
             (Document.owner_type == "user") & (Document.owner_id == user.id)]
    if p is not None:
        conds.append((Document.owner_type == user.role) & (Document.owner_id == p.id))
    if user.role in Role.STAFF:
        conds.append(Document.visibility == "APMC")
    shared = db.session.query(DocumentAccess.document_id).filter(
        (DocumentAccess.user_id == user.id) | (DocumentAccess.role == user.role))
    conds.append(Document.id.in_(shared))
    from sqlalchemy import or_

    return q.filter(or_(*conds))


def owner_user(doc):
    """User to notify for a document (owner party's user, else uploader)."""
    from app.models import Buyer, Driver, Farmer, Transporter, User

    model = {"farmer": Farmer, "buyer": Buyer, "transporter": Transporter, "driver": Driver}.get(doc.owner_type)
    if model is not None:
        p = db.session.get(model, doc.owner_id)
        if p is not None and p.user_id:
            return db.session.get(User, p.user_id)
    if doc.owner_type == "user":
        return db.session.get(User, doc.owner_id)
    return db.session.get(User, doc.uploaded_by_id) if doc.uploaded_by_id else None


def expiry_reminders(days=30):
    """Scheduled job: remind owners about documents expiring within `days`; flags expired ones."""
    today = date.today()
    n = 0
    rows = Document.query.filter(Document.is_latest.is_(True), Document.archived.is_(False),
                                 Document.expires_on.isnot(None),
                                 Document.expires_on <= today + timedelta(days=days)).all()
    for d in rows:
        u = owner_user(d)
        if u is None:
            continue
        notification_service.notify(u, "document.expiry", {"title": d.title, "expires": d.expires_on.isoformat()},
                                    link=f"/documents/?q={d.doc_no}")
        n += 1
    return n


def apply_retention():
    """Archive documents whose retention period ended."""
    n = 0
    for d in Document.query.filter(Document.archived.is_(False), Document.retention_until < date.today()):
        d.archived = True
        n += 1
    return n

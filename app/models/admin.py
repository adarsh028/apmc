"""Modules 22-25 - Documents, audit, reports and system administration."""
from app.extensions import db
from app.models.base import TimestampMixin
from app.utils.helpers import utcnow


class Document(TimestampMixin, db.Model):
    __tablename__ = "documents"
    id = db.Column(db.Integer, primary_key=True)
    doc_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    owner_type = db.Column(db.String(20), nullable=False, index=True)  # farmer buyer lot inspection delivery ...
    owner_id = db.Column(db.Integer, nullable=False, index=True)
    category = db.Column(db.String(30), nullable=False, index=True)
    title = db.Column(db.String(150), nullable=False)
    original_filename = db.Column(db.String(255), nullable=False)
    storage_backend = db.Column(db.String(10), default="local")
    storage_ref = db.Column(db.String(255), nullable=False)
    mime_type = db.Column(db.String(80))
    size_bytes = db.Column(db.Integer)
    sha256 = db.Column(db.String(64), nullable=False, index=True)
    version = db.Column(db.Integer, default=1)
    root_id = db.Column(db.Integer, db.ForeignKey("documents.id"))  # first version
    is_latest = db.Column(db.Boolean, default=True, index=True)
    verification_status = db.Column(db.String(10), default="PENDING")  # PENDING VERIFIED REJECTED
    verified_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    verified_at = db.Column(db.DateTime)
    verification_note = db.Column(db.String(255))
    issued_on = db.Column(db.Date)
    expires_on = db.Column(db.Date, index=True)
    visibility = db.Column(db.String(10), default="PRIVATE")  # PRIVATE APMC PUBLIC
    signature = db.Column(db.Text)  # detached digital signature (base64), optional
    signer = db.Column(db.String(120))
    signature_valid = db.Column(db.Boolean)
    archived = db.Column(db.Boolean, default=False, index=True)
    retention_until = db.Column(db.Date)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))

    uploaded_by = db.relationship("User", foreign_keys=[uploaded_by_id])
    verified_by = db.relationship("User", foreign_keys=[verified_by_id])


class DocumentAccess(db.Model):
    __tablename__ = "document_access"
    id = db.Column(db.Integer, primary_key=True)
    document_id = db.Column(db.Integer, db.ForeignKey("documents.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    role = db.Column(db.String(20), nullable=True)
    can_view = db.Column(db.Boolean, default=True)
    granted_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, default=utcnow)


class AuditLog(db.Model):
    """Append-only audit trail. Rows are hash-chained; UPDATE/DELETE are refused by ORM guard + DB trigger."""

    __tablename__ = "audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.String(36), unique=True, nullable=False)
    category = db.Column(db.String(12), nullable=False, index=True)
    # AUTH RECORD APPROVAL SEAL PAYMENT API SECURITY DATA_ACCESS SYSTEM
    action = db.Column(db.String(60), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), index=True)
    username = db.Column(db.String(64))
    user_role = db.Column(db.String(20))
    entity_type = db.Column(db.String(30), index=True)
    entity_id = db.Column(db.String(60), index=True)
    old_value_hash = db.Column(db.String(64))
    new_value_hash = db.Column(db.String(64))
    changes = db.Column(db.JSON)  # field names changed (no sensitive values)
    ip = db.Column(db.String(45))
    user_agent = db.Column(db.String(255))
    apmc_id = db.Column(db.Integer)
    result = db.Column(db.String(10), default="SUCCESS")  # SUCCESS FAILURE DENIED
    remarks = db.Column(db.String(500))
    prev_hash = db.Column(db.String(64), nullable=False)
    row_hash = db.Column(db.String(64), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, index=True)


class ReportRecord(TimestampMixin, db.Model):
    __tablename__ = "report_records"
    id = db.Column(db.Integer, primary_key=True)
    report_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    code = db.Column(db.String(8), nullable=False, index=True)
    title = db.Column(db.String(150), nullable=False)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"))
    period_from = db.Column(db.Date)
    period_to = db.Column(db.Date)
    params = db.Column(db.JSON)
    version = db.Column(db.Integer, default=1)
    status = db.Column(db.String(14), default="DRAFT", index=True)
    # DRAFT UNDER_REVIEW VERIFIED APPROVED REJECTED FINAL CANCELLED ARCHIVED
    row_count = db.Column(db.Integer)
    data_checksum = db.Column(db.String(64), index=True)
    snapshot = db.Column(db.JSON)  # frozen data used for exports & verification
    generated_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    verified_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_at = db.Column(db.DateTime)
    signature = db.Column(db.Text)
    remarks = db.Column(db.String(255))

    apmc = db.relationship("Apmc")
    generated_by = db.relationship("User", foreign_keys=[generated_by_id])
    approved_by = db.relationship("User", foreign_keys=[approved_by_id])


class SystemSetting(db.Model):
    __tablename__ = "system_settings"
    key = db.Column(db.String(60), primary_key=True)
    value = db.Column(db.Text)
    value_type = db.Column(db.String(10), default="str")  # str int float bool json
    group = db.Column(db.String(30), default="general")
    description = db.Column(db.String(255))
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))


class JobRun(db.Model):
    __tablename__ = "job_runs"
    id = db.Column(db.Integer, primary_key=True)
    job_name = db.Column(db.String(60), nullable=False, index=True)
    trigger = db.Column(db.String(12), default="SCHEDULE")  # SCHEDULE MANUAL CLI
    started_at = db.Column(db.DateTime, nullable=False)
    finished_at = db.Column(db.DateTime)
    status = db.Column(db.String(10), default="RUNNING")  # RUNNING SUCCESS FAILED
    output = db.Column(db.Text)


class BackupRecord(db.Model):
    __tablename__ = "backup_records"
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    size_bytes = db.Column(db.Integer)
    sha256 = db.Column(db.String(64))
    kind = db.Column(db.String(10), default="FULL")
    created_at = db.Column(db.DateTime, default=utcnow)
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    restored_at = db.Column(db.DateTime)
    note = db.Column(db.String(255))


class IntegrationLog(db.Model):
    """Every call to an external (simulated) integration is logged for monitoring."""

    __tablename__ = "integration_logs"
    id = db.Column(db.Integer, primary_key=True)
    integration = db.Column(db.String(20), nullable=False, index=True)
    operation = db.Column(db.String(40), nullable=False)
    provider = db.Column(db.String(20))
    success = db.Column(db.Boolean, default=True)
    latency_ms = db.Column(db.Integer)
    request_ref = db.Column(db.String(64))
    error = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, default=utcnow, index=True)


class IdSequence(db.Model):
    __tablename__ = "id_sequences"
    key = db.Column(db.String(60), primary_key=True)
    value = db.Column(db.Integer, nullable=False, default=0)

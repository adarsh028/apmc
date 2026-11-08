"""Modules 17-21 - Fraud, ledger, notifications, grievances, compliance."""
from app.extensions import db
from app.models.base import SerializeMixin, TimestampMixin


# ----------------------------------------------------------------- 17. AI fraud & anomaly
class FraudAlert(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "fraud_alerts"
    id = db.Column(db.Integer, primary_key=True)
    alert_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), index=True)
    entity_type = db.Column(db.String(20), nullable=False, index=True)
    entity_id = db.Column(db.Integer, nullable=False)
    entity_ref = db.Column(db.String(60))
    anomaly_type = db.Column(db.String(40), nullable=False, index=True)
    risk_score = db.Column(db.Integer, nullable=False)  # 0-100
    severity = db.Column(db.String(8), default="MEDIUM")  # LOW MEDIUM HIGH CRITICAL
    detection_method = db.Column(db.String(30), default="RULE")  # RULE | STATISTICAL | ML
    model_version = db.Column(db.String(20))
    description = db.Column(db.String(500), nullable=False)
    evidence = db.Column(db.JSON)
    recommended_action = db.Column(db.String(255))
    fingerprint = db.Column(db.String(64), index=True)  # dedupe key
    status = db.Column(db.String(14), default="OPEN", index=True)  # OPEN UNDER_REVIEW CONFIRMED DISMISSED ESCALATED
    assigned_to_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    decision = db.Column(db.String(30))
    decision_notes = db.Column(db.Text)
    action_taken = db.Column(db.String(255))
    closed_at = db.Column(db.DateTime)

    assigned_to = db.relationship("User", foreign_keys=[assigned_to_id])
    reviewed_by = db.relationship("User", foreign_keys=[reviewed_by_id])


class RiskScore(db.Model):
    __tablename__ = "risk_scores"
    id = db.Column(db.Integer, primary_key=True)
    entity_type = db.Column(db.String(20), nullable=False)
    entity_id = db.Column(db.Integer, nullable=False)
    score = db.Column(db.Integer, default=0)
    factors = db.Column(db.JSON)
    model_version = db.Column(db.String(20))
    updated_at = db.Column(db.DateTime, nullable=False)
    __table_args__ = (db.UniqueConstraint("entity_type", "entity_id", name="uq_risk_entity"),)


# ----------------------------------------------------------------- 18. blockchain ledger
class LedgerEntry(db.Model):
    """Hash-chained anchor of a critical event. Contains hashes only - never personal data."""

    __tablename__ = "ledger_entries"
    id = db.Column(db.Integer, primary_key=True)
    seq = db.Column(db.Integer, unique=True, nullable=False, index=True)
    tx_ref = db.Column(db.String(80), unique=True, nullable=False)
    event_type = db.Column(db.String(40), nullable=False, index=True)
    entity_type = db.Column(db.String(20), nullable=False)
    entity_ref = db.Column(db.String(60), nullable=False, index=True)
    payload_hash = db.Column(db.String(64), nullable=False)
    prev_hash = db.Column(db.String(64), nullable=False)
    entry_hash = db.Column(db.String(64), nullable=False)
    block_id = db.Column(db.Integer, db.ForeignKey("ledger_blocks.id"), index=True)
    created_at = db.Column(db.DateTime, nullable=False)


class LedgerBlock(db.Model):
    __tablename__ = "ledger_blocks"
    id = db.Column(db.Integer, primary_key=True)
    height = db.Column(db.Integer, unique=True, nullable=False)
    merkle_root = db.Column(db.String(64), nullable=False)
    prev_block_hash = db.Column(db.String(64), nullable=False)
    block_hash = db.Column(db.String(64), nullable=False)
    signature = db.Column(db.Text, nullable=False)
    signer_key_id = db.Column(db.String(40))
    entry_count = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False)
    entries = db.relationship("LedgerEntry", backref="block", lazy="dynamic", order_by="LedgerEntry.seq")


# ----------------------------------------------------------------- 19. notifications
class Notification(db.Model):
    __tablename__ = "notifications"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    recipient = db.Column(db.String(120))  # phone/email for SMS/EMAIL
    channel = db.Column(db.String(8), nullable=False, index=True)  # IN_APP SMS EMAIL PUSH
    event = db.Column(db.String(40), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    body = db.Column(db.Text, nullable=False)
    link = db.Column(db.String(255))
    status = db.Column(db.String(10), default="QUEUED", index=True)  # QUEUED SENT DELIVERED FAILED READ
    attempts = db.Column(db.Integer, default=0)
    provider = db.Column(db.String(20))
    provider_ref = db.Column(db.String(64))
    error = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, nullable=False, index=True)
    sent_at = db.Column(db.DateTime)
    delivered_at = db.Column(db.DateTime)
    read_at = db.Column(db.DateTime)

    user = db.relationship("User")


class NotificationTemplate(db.Model):
    __tablename__ = "notification_templates"
    id = db.Column(db.Integer, primary_key=True)
    event = db.Column(db.String(40), nullable=False)
    channel = db.Column(db.String(8), nullable=False)
    lang = db.Column(db.String(5), default="en")
    subject = db.Column(db.String(200), nullable=False)
    body = db.Column(db.Text, nullable=False)  # str.format(**context)
    active = db.Column(db.Boolean, default=True)
    __table_args__ = (db.UniqueConstraint("event", "channel", "lang", name="uq_notif_template"),)


class NotificationPreference(db.Model):
    __tablename__ = "notification_preferences"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    channel = db.Column(db.String(8), nullable=False)
    event = db.Column(db.String(40), default="*")
    enabled = db.Column(db.Boolean, default=True)
    __table_args__ = (db.UniqueConstraint("user_id", "channel", "event", name="uq_notif_pref"),)


# ----------------------------------------------------------------- 20. grievances
class Grievance(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "grievances"
    id = db.Column(db.Integer, primary_key=True)
    grievance_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), index=True)
    complainant_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    stakeholder_type = db.Column(db.String(20), nullable=False)
    category = db.Column(db.String(20), nullable=False, index=True)
    # QUALITY QUANTITY PAYMENT TRANSPORT DELIVERY SEAL REGISTRATION AUCTION OTHER
    related_type = db.Column(db.String(20))  # lot | order | shipment | seal | auction | payment
    related_id = db.Column(db.Integer)
    related_ref = db.Column(db.String(60))
    subject = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    priority = db.Column(db.String(8), default="MEDIUM")  # LOW MEDIUM HIGH
    status = db.Column(db.String(14), default="OPEN", index=True)
    # OPEN ASSIGNED INVESTIGATING HEARING RESOLVED CLOSED REJECTED APPEALED
    assigned_officer_id = db.Column(db.Integer, db.ForeignKey("users.id"), index=True)
    assigned_at = db.Column(db.DateTime)
    sla_due_at = db.Column(db.DateTime)
    sla_breached = db.Column(db.Boolean, default=False)
    decision = db.Column(db.Text)
    resolution = db.Column(db.String(30))  # IN_FAVOUR_COMPLAINANT AGAINST PARTIAL WITHDRAWN
    compensation_amount = db.Column(db.Numeric(14, 2))
    resolved_at = db.Column(db.DateTime)
    closed_at = db.Column(db.DateTime)
    appeal_reason = db.Column(db.Text)
    appeal_status = db.Column(db.String(12))  # FILED UPHELD OVERTURNED
    appeal_decided_at = db.Column(db.DateTime)
    satisfaction = db.Column(db.Integer)

    complainant = db.relationship("User", foreign_keys=[complainant_id])
    assigned_officer = db.relationship("User", foreign_keys=[assigned_officer_id])
    notes = db.relationship("GrievanceNote", backref="grievance", lazy="dynamic", order_by="GrievanceNote.id")


class GrievanceNote(db.Model):
    __tablename__ = "grievance_notes"
    id = db.Column(db.Integer, primary_key=True)
    grievance_id = db.Column(db.Integer, db.ForeignKey("grievances.id"), nullable=False, index=True)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    note_type = db.Column(db.String(12), default="NOTE")  # NOTE INVESTIGATION HEARING DECISION STATUS APPEAL
    content = db.Column(db.Text, nullable=False)
    hearing_at = db.Column(db.DateTime)
    attendees = db.Column(db.String(255))
    internal = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, nullable=False)
    author = db.relationship("User")


# ----------------------------------------------------------------- 21. compliance
class ComplianceRule(TimestampMixin, db.Model):
    __tablename__ = "compliance_rules"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(30), unique=True, nullable=False)
    name = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text)
    entity_type = db.Column(db.String(20), nullable=False)  # buyer driver vehicle transporter farmer order seal
    check_type = db.Column(db.String(30), nullable=False)  # registered automated check function key
    severity = db.Column(db.String(8), default="MEDIUM")
    params = db.Column(db.JSON)
    checklist = db.Column(db.JSON)  # manual checklist items
    active = db.Column(db.Boolean, default=True)


class ComplianceCheck(db.Model):
    __tablename__ = "compliance_checks"
    id = db.Column(db.Integer, primary_key=True)
    check_no = db.Column(db.String(40), unique=True, nullable=False)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), index=True)
    rule_id = db.Column(db.Integer, db.ForeignKey("compliance_rules.id"), nullable=False, index=True)
    entity_type = db.Column(db.String(20), nullable=False)
    entity_id = db.Column(db.Integer, nullable=False)
    entity_ref = db.Column(db.String(60))
    result = db.Column(db.String(6), nullable=False)  # PASS | FAIL
    violation_type = db.Column(db.String(60))
    severity = db.Column(db.String(8))
    details = db.Column(db.String(500))
    checklist_answers = db.Column(db.JSON)
    corrective_action = db.Column(db.String(255))
    responsible_officer_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    due_date = db.Column(db.Date)
    closure_status = db.Column(db.String(10), default="OPEN")  # OPEN CLOSED WAIVED (FAIL only) / NA
    closed_at = db.Column(db.DateTime)
    checked_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    checked_at = db.Column(db.DateTime, nullable=False, index=True)
    audit_id = db.Column(db.Integer, db.ForeignKey("regulatory_audits.id"))

    rule = db.relationship("ComplianceRule")
    responsible_officer = db.relationship("User", foreign_keys=[responsible_officer_id])


class ShowCauseNotice(TimestampMixin, db.Model):
    __tablename__ = "show_cause_notices"
    id = db.Column(db.Integer, primary_key=True)
    notice_no = db.Column(db.String(40), unique=True, nullable=False)
    check_id = db.Column(db.Integer, db.ForeignKey("compliance_checks.id"))
    entity_type = db.Column(db.String(20), nullable=False)
    entity_id = db.Column(db.Integer, nullable=False)
    entity_ref = db.Column(db.String(60))
    issued_to_user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    issued_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    reason = db.Column(db.Text, nullable=False)
    due_date = db.Column(db.Date, nullable=False)
    response = db.Column(db.Text)
    responded_at = db.Column(db.DateTime)
    status = db.Column(db.String(12), default="ISSUED")  # ISSUED RESPONDED ACTION_TAKEN CLOSED
    corrective_action = db.Column(db.Text)
    penalty_amount = db.Column(db.Numeric(14, 2))
    action = db.Column(db.String(20))  # WARNING PENALTY SUSPENSION CANCELLATION NONE
    closed_at = db.Column(db.DateTime)

    check = db.relationship("ComplianceCheck")
    issued_to = db.relationship("User", foreign_keys=[issued_to_user_id])
    issued_by = db.relationship("User", foreign_keys=[issued_by_id])


class RegulatoryAudit(TimestampMixin, db.Model):
    __tablename__ = "regulatory_audits"
    id = db.Column(db.Integer, primary_key=True)
    audit_no = db.Column(db.String(40), unique=True, nullable=False)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"))
    title = db.Column(db.String(150), nullable=False)
    scope = db.Column(db.Text)
    period_from = db.Column(db.Date)
    period_to = db.Column(db.Date)
    auditor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    status = db.Column(db.String(12), default="PLANNED")  # PLANNED IN_PROGRESS COMPLETED
    findings = db.Column(db.Text)
    completed_at = db.Column(db.DateTime)
    checks = db.relationship("ComplianceCheck", backref="audit", lazy="dynamic")

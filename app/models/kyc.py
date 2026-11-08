"""Module 2 - Government UID and KYC Verification."""
from app.extensions import db
from app.models.base import SerializeMixin, TimestampMixin
from app.utils.helpers import utcnow


class KycIdType:
    AADHAAR = "AADHAAR"
    PAN = "PAN"
    GSTIN = "GSTIN"
    DL = "DL"
    VOTER = "VOTER"
    FARMER_ID = "FARMER_ID"
    RC = "RC"
    ALL = [AADHAAR, PAN, GSTIN, DL, VOTER, FARMER_ID, RC]
    LABELS = {
        AADHAAR: "Aadhaar",
        PAN: "PAN",
        GSTIN: "GSTIN",
        DL: "Driving Licence",
        VOTER: "Voter ID (EPIC)",
        FARMER_ID: "Farmer Registry ID",
        RC: "Vehicle RC",
    }


class KycVerification(TimestampMixin, SerializeMixin, db.Model):
    """One verification attempt of one government ID for one subject. Raw IDs are never stored."""

    __tablename__ = "kyc_verifications"
    id = db.Column(db.Integer, primary_key=True)
    subject_type = db.Column(db.String(20), nullable=False, index=True)  # farmer|buyer|transporter|driver|user|vehicle
    subject_id = db.Column(db.Integer, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    id_type = db.Column(db.String(12), nullable=False)
    masked_value = db.Column(db.String(32), nullable=False)
    token = db.Column(db.String(64), nullable=False, index=True)
    method = db.Column(db.String(20), default="ONLINE")  # ONLINE | DIGILOCKER | OFFLINE_XML | MANUAL
    provider = db.Column(db.String(40))
    reference = db.Column(db.String(64))
    status = db.Column(db.String(12), default="PENDING", index=True)  # PENDING VERIFIED REJECTED EXPIRED
    name_on_record = db.Column(db.String(120))
    name_match_score = db.Column(db.Integer)
    verified_at = db.Column(db.DateTime)
    expires_at = db.Column(db.Date)
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    remarks = db.Column(db.String(255))
    consent_id = db.Column(db.Integer, db.ForeignKey("consent_records.id"))
    is_current = db.Column(db.Boolean, default=True, index=True)

    reviewed_by = db.relationship("User", foreign_keys=[reviewed_by_id])
    consent = db.relationship("ConsentRecord")


class ConsentRecord(db.Model):
    __tablename__ = "consent_records"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    subject_type = db.Column(db.String(20))
    subject_id = db.Column(db.Integer)
    purpose = db.Column(db.String(80), nullable=False)
    consent_text = db.Column(db.Text, nullable=False)
    consent_version = db.Column(db.String(10), default="1.0")
    given_at = db.Column(db.DateTime, default=utcnow)
    ip = db.Column(db.String(45))
    revoked_at = db.Column(db.DateTime)


class KycRegistryRecord(db.Model):
    """Simulated external government registry (UIDAI/NSDL/GSTN/Parivahan) for name cross-checks."""

    __tablename__ = "kyc_registry_records"
    id = db.Column(db.Integer, primary_key=True)
    id_type = db.Column(db.String(12), nullable=False)
    token = db.Column(db.String(64), nullable=False, index=True)
    name = db.Column(db.String(120))
    valid_to = db.Column(db.Date)
    status = db.Column(db.String(12), default="ACTIVE")
    extra = db.Column(db.JSON)

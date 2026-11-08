"""Module 2 - Government UID & KYC verification. Raw IDs never persist: only mask + HMAC token."""
from datetime import date, timedelta

from app.extensions import db
from app.integrations import get_adapter, log_call
from app.integrations.kyc.simulated import normalize, validate_format
from app.models.kyc import ConsentRecord, KycIdType, KycVerification
from app.services import audit_service, notification_service
from app.services.errors import ValidationError
from app.utils.crypto import mask_value, uid_token
from app.utils.helpers import client_ip, utcnow

CONSENT_TEXT = ("I hereby give my consent to the APMC to verify my identity document with the issuing government "
                "authority for the purpose of registration and transactions on the APMC e-Seal platform. I understand "
                "that the full ID number will not be stored and only a masked value and verification reference will "
                "be retained.")

ALLOWED = {
    "farmer": ["AADHAAR", "FARMER_ID", "VOTER", "PAN"],
    "buyer": ["PAN", "GSTIN", "AADHAAR"],
    "transporter": ["PAN", "GSTIN", "AADHAAR"],
    "driver": ["AADHAAR", "DL", "VOTER"],
    "vehicle": ["RC"],
    "user": ["AADHAAR", "PAN", "VOTER"],
}


def subject_type_of(subject):
    return {"Farmer": "farmer", "Buyer": "buyer", "Transporter": "transporter", "Driver": "driver",
            "Vehicle": "vehicle", "User": "user"}[subject.__class__.__name__]


def subject_name(subject):
    for attr in ("full_name", "contact_name", "name", "business_name"):
        v = getattr(subject, attr, None)
        if v:
            return v
    return getattr(subject, "reg_no", "")


def record_consent(user, subject_type, subject_id, purpose="KYC verification"):
    c = ConsentRecord(user_id=getattr(user, "id", None), subject_type=subject_type, subject_id=subject_id,
                      purpose=purpose, consent_text=CONSENT_TEXT, ip=client_ip(), given_at=utcnow())
    db.session.add(c)
    db.session.flush()
    return c


def verify(subject, id_type, value, user, consent=False, method="ONLINE", claimed_name=None):
    stype = subject_type_of(subject)
    if id_type not in ALLOWED.get(stype, KycIdType.ALL):
        raise ValidationError(f"{KycIdType.LABELS.get(id_type, id_type)} is not accepted for {stype}")
    if not consent:
        raise ValidationError("Consent is required for identity verification")
    if method not in ("ONLINE", "DIGILOCKER", "OFFLINE_XML", "MANUAL"):
        raise ValidationError("Invalid verification method")
    ok, err = validate_format(id_type, value)
    norm = normalize(id_type, value)
    token = uid_token(id_type, norm)
    # same ID already verified for another subject of same type -> duplicate identity
    dup = KycVerification.query.filter(KycVerification.token == token, KycVerification.status == "VERIFIED",
                                       KycVerification.subject_type == stype,
                                       KycVerification.subject_id != subject.id).first()
    consent_rec = record_consent(user, stype, subject.id)
    for old in KycVerification.query.filter_by(subject_type=stype, subject_id=subject.id, id_type=id_type,
                                                is_current=True):
        old.is_current = False
    kv = KycVerification(subject_type=stype, subject_id=subject.id, user_id=getattr(user, "id", None),
                         id_type=id_type, masked_value=mask_value(norm, 4, id_type), token=token, method=method,
                         consent_id=consent_rec.id, is_current=True)
    db.session.add(kv)
    if not ok:
        kv.status, kv.remarks = "REJECTED", err
    elif dup:
        kv.status, kv.remarks = "REJECTED", "This ID is already registered to another account"
    else:
        adapter = get_adapter("kyc")
        res = log_call("kyc", f"verify_{id_type}", adapter.name,
                       lambda: adapter.verify(id_type, norm, token, claimed_name or subject_name(subject), method))
        kv.status, kv.reference, kv.provider = res.status, res.reference, adapter.PROVIDERS.get(id_type, adapter.name)
        kv.name_on_record, kv.name_match_score, kv.remarks = res.name_on_record, res.name_match, res.message
        kv.expires_at = res.valid_to
        if res.status == "VERIFIED":
            kv.verified_at = utcnow()
    db.session.flush()
    # propagate masked values onto profile
    if kv.status == "VERIFIED":
        if id_type == "PAN" and hasattr(subject, "pan_masked"):
            subject.pan_masked = kv.masked_value
        if id_type == "AADHAAR" and hasattr(subject, "uid_masked"):
            subject.uid_masked = kv.masked_value
        if id_type == "GSTIN" and hasattr(subject, "gstin"):
            subject.gstin = norm  # GSTIN is public business information
        if id_type == "DL" and stype == "driver" and kv.expires_at and subject.dl_valid_to is None:
            subject.dl_valid_to = kv.expires_at
    audit_service.log("kyc_verification", "DATA_ACCESS", kv, result="SUCCESS" if kv.status == "VERIFIED" else "FAILURE",
                      remarks=f"{id_type} {kv.masked_value}: {kv.status} {kv.remarks or ''}")
    target_user = getattr(subject, "user", None)
    if target_user:
        notification_service.notify(target_user, "kyc.result", {"id_type": KycIdType.LABELS[id_type],
                                                                "masked": kv.masked_value, "status": kv.status,
                                                                "message": kv.remarks or ""})
    return kv


def manual_review(kv, officer, approve, remarks):
    if not officer.can("kyc.verify"):
        from app.services.errors import PermissionDenied

        raise PermissionDenied("Not authorised")
    if not remarks:
        raise ValidationError("Review remarks are required")
    kv.status = "VERIFIED" if approve else "REJECTED"
    kv.reviewed_by_id, kv.remarks = officer.id, f"Manual review: {remarks}"
    if approve:
        kv.verified_at = utcnow()
    audit_service.log("kyc_manual_review", "APPROVAL", kv, remarks=remarks)
    return kv


def current(subject):
    return KycVerification.query.filter_by(subject_type=subject_type_of(subject), subject_id=subject.id,
                                           is_current=True).order_by(KycVerification.id.desc()).all()


def history(subject):
    return KycVerification.query.filter_by(subject_type=subject_type_of(subject), subject_id=subject.id) \
        .order_by(KycVerification.id.desc()).all()


def has_verified(subject, id_types):
    today = date.today()
    q = KycVerification.query.filter(KycVerification.subject_type == subject_type_of(subject),
                                     KycVerification.subject_id == subject.id, KycVerification.is_current.is_(True),
                                     KycVerification.status == "VERIFIED", KycVerification.id_type.in_(id_types))
    return any(kv.expires_at is None or kv.expires_at >= today for kv in q)


def expire_and_remind(days=30):
    """Scheduled: mark expired verifications, remind subjects of upcoming expiry."""
    today = date.today()
    expired = reminded = 0
    for kv in KycVerification.query.filter(KycVerification.status == "VERIFIED", KycVerification.is_current.is_(True),
                                           KycVerification.expires_at.isnot(None)):
        if kv.expires_at < today:
            kv.status = "EXPIRED"
            expired += 1
        elif kv.expires_at <= today + timedelta(days=days) and kv.user_id:
            notification_service.notify(kv.user_id, "document.expiry", {
                "title": f"{KycIdType.LABELS[kv.id_type]} {kv.masked_value}", "expires": kv.expires_at.isoformat()})
            reminded += 1
    return {"expired": expired, "reminded": reminded}

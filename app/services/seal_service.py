"""Module 9 - Digital Produce Seal Management: generation, signing, QR, scanning, revocation."""
import os
import secrets

import qrcode
from flask import current_app

from app.extensions import db
from app.integrations.devices.base import normalize_tag
from app.models.seal import Seal, SealEvent, SealScan, SealStatus
from app.services import audit_service, fraud_service, ledger_service
from app.services.errors import NotFound, ValidationError
from app.utils.crypto import canonical_json, sha256_hex, sign, verify_signature
from app.utils.helpers import client_ip, utcnow
from app.utils.ids import next_id

ENCODINGS = ["QR", "UID", "RFID", "NFC"]


def _uid_code():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    while True:
        code = "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3))
        if not Seal.query.filter_by(uid_code=code).first():
            return code


def build_payload(seal_id, uid_code, lot, inspection, issued_at, version=1, previous=None):
    """The canonical record that is hashed and signed. Contains identifiers, not personal data."""
    return {
        "v": version,
        "seal_id": seal_id,
        "uid": uid_code,
        "lot_no": lot.lot_no,
        "farmer_code": lot.farmer.farmer_code,
        "apmc_code": lot.apmc.code,
        "commodity": lot.commodity.code,
        "variety": lot.variety.name if lot.variety else None,
        "grade": inspection.final_grade.code if inspection and inspection.final_grade else None,
        "net_qty": str(inspection.net_weight if inspection else lot.declared_qty),
        "unit": lot.unit,
        "bags": inspection.bags_count if inspection else lot.bags_count,
        "inspection_report": inspection.report_no if inspection else None,
        "inspection_hash": inspection.report_hash if inspection else None,
        "geo": [round(lot.source_lat, 5), round(lot.source_lng, 5)] if lot.source_lat is not None else None,
        "issued_at": issued_at.isoformat(timespec="seconds"),
        "prev_seal": previous,
    }


def verify_url(seal):
    base = current_app.config["PLATFORM_BASE_URL"].rstrip("/")
    return f"{base}/verify/{seal.seal_id}?h={seal.payload_hash[:16]}"


def render_qr(seal):
    folder = current_app.config["QR_FOLDER"]
    os.makedirs(folder, exist_ok=True)
    img = qrcode.make(verify_url(seal), box_size=8, border=2,
                      error_correction=qrcode.constants.ERROR_CORRECT_Q)
    fname = f"{seal.seal_id}.png"
    img.save(os.path.join(folder, fname))
    seal.qr_path = f"qr_seals/{fname}"
    return seal.qr_path


def generate(lot, inspection, actor, encoding="QR", tag_id=None, previous_seal=None):
    """Generate a seal for an inspected lot (state GENERATED)."""
    from app.models.produce import LotStatus

    if encoding not in ENCODINGS:
        raise ValidationError("Unsupported seal encoding")
    if inspection is None or inspection.status != "APPROVED" or inspection.result != "PASS":
        raise ValidationError("An approved, passed inspection is required before sealing")
    if lot.status not in (LotStatus.INSPECTED, LotStatus.SEALED) and previous_seal is None:
        raise ValidationError(f"Lot is {lot.status}; it must be INSPECTED to be sealed")
    active = Seal.query.filter(Seal.lot_id == lot.id, Seal.status != SealStatus.REVOKED).first()
    if active and previous_seal is None:
        raise ValidationError(f"Lot already has seal {active.seal_id}")
    if encoding in ("RFID", "NFC"):
        tag_id = normalize_tag(tag_id)
        if len(tag_id) < 8:
            raise ValidationError("RFID/NFC tag serial (min 8 hex chars) is required")
        if Seal.query.filter_by(tag_id=tag_id).first():
            raise ValidationError("This RFID/NFC tag is already bound to another seal")
    else:
        tag_id = None

    seal_id = next_id("seal", lot.apmc.code, width=7)
    uid_code = _uid_code()
    now = utcnow()
    version = (previous_seal.version + 1) if previous_seal else 1
    payload = build_payload(seal_id, uid_code, lot, inspection, now, version,
                            previous_seal.seal_id if previous_seal else None)
    canon = canonical_json(payload)
    signature, key_id = sign(canon, "seal")
    seal = Seal(seal_id=seal_id, lot_id=lot.id, farmer_id=lot.farmer_id, apmc_id=lot.apmc_id,
                inspection_id=inspection.id, encoding=encoding, uid_code=uid_code, tag_id=tag_id,
                payload_json=canon, payload_hash=sha256_hex(canon), signature=signature, key_id=key_id,
                status=SealStatus.GENERATED, version=version,
                previous_seal_id=previous_seal.id if previous_seal else None, issued_by_id=actor.id)
    db.session.add(seal)
    db.session.flush()
    render_qr(seal)
    entry = ledger_service.anchor("SEAL_GENERATED", "seal", seal.seal_id,
                                  {"seal_id": seal.seal_id, "payload_hash": seal.payload_hash, "key_id": key_id})
    seal.ledger_ref = entry.tx_ref
    db.session.add(SealEvent(seal_id=seal.id, event_type="GENERATED", from_status=None,
                             to_status=SealStatus.GENERATED, actor_id=actor.id, actor_role=actor.role,
                             lat=lot.source_lat, lng=lot.source_lng, location_label=lot.source_address,
                             note=f"Generated ({encoding})" + (f", replaces {previous_seal.seal_id}" if previous_seal else ""),
                             ledger_entry_id=entry.id, created_at=now))
    if lot.status == LotStatus.INSPECTED:
        from app.services import produce_service

        produce_service.set_status(lot, LotStatus.SEALED, actor, f"Seal {seal.seal_id} generated")
    audit_service.log("seal_generated", "SEAL", seal, new=seal)
    from app.services import notification_service

    if lot.farmer.user:
        notification_service.notify(lot.farmer.user, "seal.generated", {"seal_id": seal.seal_id, "lot_no": lot.lot_no},
                                    link=f"/seals/{seal.seal_id}")
    return seal


def integrity(seal):
    """Recompute hash and check signature. Returns dict(ok, hash_ok, signature_ok)."""
    hash_ok = sha256_hex(seal.payload_json) == seal.payload_hash
    sig_ok = verify_signature(seal.payload_json, seal.signature, "seal")
    return {"ok": hash_ok and sig_ok, "hash_ok": hash_ok, "signature_ok": sig_ok}


def find(code):
    """Resolve a seal from seal id, UID code, RFID/NFC tag or verify URL."""
    if not code:
        return None
    code = code.strip()
    if "/verify/" in code:
        code = code.split("/verify/", 1)[1].split("?", 1)[0]
    s = Seal.query.filter((Seal.seal_id == code) | (Seal.uid_code == code.upper())).first()
    if s is None:
        tag = normalize_tag(code)
        if tag:
            s = Seal.query.filter_by(tag_id=tag).first()
    return s


def scan(code, scan_type, actor=None, method="QR", lat=None, lng=None, location_label=None,
         presented_hash=None, shipment=None, expected_lot_id=None):
    """Record a scan and validate the seal. Returns (seal|None, SealScan)."""
    seal = find(code)
    now = utcnow()
    if seal is None:
        sc = SealScan(seal_id=None, seal_code_presented=(code or "")[:64], scanned_by_id=getattr(actor, "id", None),
                      scan_type=scan_type, method=method, lat=lat, lng=lng, location_label=location_label,
                      result="NOT_FOUND", detail="No such seal registered", ip=client_ip(), created_at=now,
                      shipment_id=getattr(shipment, "id", None))
        db.session.add(sc)
        db.session.flush()
        return None, sc
    integ = integrity(seal)
    result, detail = "VALID", "Seal authentic"
    if not integ["ok"]:
        result, detail = "INVALID", "Hash/signature verification failed"
    elif presented_hash and not seal.payload_hash.startswith(presented_hash.lower()):
        result, detail = "MISMATCH", "Presented QR hash does not match registered seal"
    elif seal.status == SealStatus.REVOKED:
        result, detail = "REVOKED", f"Seal revoked: {seal.revocation_reason}"
    elif seal.status == SealStatus.SUSPENDED:
        result, detail = "SUSPENDED", "Seal suspended by APMC"
    elif expected_lot_id is not None and seal.lot_id != expected_lot_id:
        result, detail = "MISMATCH", "Seal does not belong to the expected produce lot"
    elif shipment is not None and shipment.seal_id != seal.id:
        result, detail = "MISMATCH", "Seal does not belong to this shipment"
    sc = SealScan(seal_id=seal.id, seal_code_presented=(code or "")[:64], scanned_by_id=getattr(actor, "id", None),
                  scan_type=scan_type, method=method, hash_presented=presented_hash, lat=lat, lng=lng,
                  location_label=location_label, result=result, detail=detail, ip=client_ip(), created_at=now,
                  shipment_id=getattr(shipment, "id", None))
    db.session.add(sc)
    db.session.flush()
    if scan_type != "PUBLIC" or result != "VALID":
        db.session.add(SealEvent(seal_id=seal.id, event_type=f"SCAN_{scan_type}", from_status=seal.status,
                                 to_status=seal.status, actor_id=getattr(actor, "id", None),
                                 actor_role=getattr(actor, "role", "public"), lat=lat, lng=lng,
                                 location_label=location_label, note=detail, validation=result, created_at=now))
    fraud_service.on_seal_scan(seal, sc)
    return seal, sc


def attach(seal, actor, lat=None, lng=None, labels=1, note=None):
    """Record the physical attachment of printed labels / tags to bags."""
    if seal.status not in (SealStatus.GENERATED, SealStatus.VERIFIED):
        raise ValidationError("Labels can only be attached before activation")
    seal.attached_at = utcnow()
    seal.attached_by_id = actor.id
    seal.labels_printed = max(seal.labels_printed or 0, labels)
    db.session.add(SealEvent(seal_id=seal.id, event_type="ATTACHED", from_status=seal.status, to_status=seal.status,
                             actor_id=actor.id, actor_role=actor.role, lat=lat, lng=lng,
                             note=note or f"{labels} label(s)/tag(s) attached to consignment", created_at=utcnow()))
    audit_service.log("seal_attached", "SEAL", seal)
    return seal


def record_repack(seal, actor, reason, lat=None, lng=None):
    """Any opening/transfer/repacking must be recorded and authorized (doc 7.5)."""
    if not reason:
        raise ValidationError("Reason is required")
    if not actor.can("seal.revoke"):
        from app.services.errors import PermissionDenied

        raise PermissionDenied("Only APMC may authorize opening/repacking of a sealed lot")
    db.session.add(SealEvent(seal_id=seal.id, event_type="REPACK_AUTHORIZED", from_status=seal.status,
                             to_status=seal.status, actor_id=actor.id, actor_role=actor.role, lat=lat, lng=lng,
                             note=reason[:255], created_at=utcnow()))
    audit_service.log("seal_repack_authorized", "SEAL", seal, remarks=reason)


def reissue(old_seal, actor, reason, encoding=None, tag_id=None):
    """Revoke a seal (damaged label / tag lost) and issue a new one linked to it."""
    from app.services import lifecycle

    if old_seal.status in (SealStatus.DISPATCHED, SealStatus.IN_TRANSIT, SealStatus.DELIVERED, SealStatus.COMPLETED):
        raise ValidationError("A seal cannot be reissued once the consignment has been dispatched")
    carry_status = old_seal.status if old_seal.status != SealStatus.SUSPENDED else old_seal.status_before_suspension
    lifecycle.transition(old_seal, SealStatus.REVOKED, actor, note=f"Reissue: {reason}", meta={"reason": reason})
    new = generate(old_seal.lot, old_seal.inspection, actor, encoding or old_seal.encoding, tag_id, previous_seal=old_seal)
    # carry an already-activated seal back to ACTIVE after re-verification
    if carry_status and carry_status in SealStatus.FLOW[SealStatus.FLOW.index(SealStatus.ACTIVE):]:
        new.attached_at = utcnow()
        new.attached_by_id = actor.id
        lifecycle.transition(new, SealStatus.VERIFIED, actor, note="Reissued seal verified")
        lifecycle.transition(new, SealStatus.ACTIVE, actor, note="Reissued seal activated")
    return new


def get_or_404(seal_id):
    s = Seal.query.filter_by(seal_id=seal_id).first()
    if s is None:
        raise NotFound("Seal not found")
    return s

"""Module 7 - Commodity & produce lot registration, verification and status management."""
from datetime import date

from app.extensions import db
from app.models.apmc import InspectionSchedule, SourceLocation
from app.models.commodity import Commodity, Variety
from app.models.produce import LotStatus, LotStatusHistory, ProduceLot
from app.services import audit_service, notification_service, settings_service
from app.services.errors import PermissionDenied, ValidationError
from app.utils.helpers import qty, utcnow
from app.utils.ids import next_id

L = LotStatus
EDITABLE = [L.DRAFT, L.REJECTED]
VERIFICATION_CHECKLIST = [
    ("farmer_identity", "Farmer identity & registration verified"),
    ("uid_reference", "Government UID reference verified"),
    ("land_source", "Land / produce-source information verified"),
    ("ownership", "Commodity ownership confirmed"),
    ("storage_location", "Storage location authorised"),
    ("buyer_rules", "Buyer eligibility rules applicable to lot reviewed"),
    ("regulatory", "Applicable regulatory requirements met"),
]


def set_status(lot, new_status, actor, note=None):
    old = lot.status
    if old == new_status:
        return lot
    lot.status = new_status
    db.session.add(LotStatusHistory(lot_id=lot.id, from_status=old, to_status=new_status,
                                    actor_id=getattr(actor, "id", None), note=(note or "")[:255],
                                    created_at=utcnow()))
    return lot


def _validate(data, farmer):
    errors = {}
    commodity = db.session.get(Commodity, int(data.get("commodity_id") or 0))
    if not commodity or not commodity.active:
        errors["commodity_id"] = "Select a valid commodity"
    variety = None
    if data.get("variety_id"):
        variety = db.session.get(Variety, int(data["variety_id"]))
        if not variety or (commodity and variety.commodity_id != commodity.id):
            errors["variety_id"] = "Variety does not belong to commodity"
    try:
        q = qty(data.get("declared_qty"))
        if q <= 0:
            raise ValueError
    except Exception:  # noqa: BLE001
        errors["declared_qty"] = "Quantity must be a positive number"
        q = None
    hd = data.get("harvest_date")
    if hd and hd > date.today():
        errors["harvest_date"] = "Harvest date cannot be in the future"
    esd = data.get("expected_sale_date")
    if esd and hd and esd < hd:
        errors["expected_sale_date"] = "Expected sale date must be after harvest"
    src = None
    if data.get("source_location_id"):
        src = db.session.get(SourceLocation, int(data["source_location_id"]))
        if not src or (src.farmer_id and src.farmer_id != farmer.id):
            errors["source_location_id"] = "Invalid source location"
    lat, lng = data.get("source_lat"), data.get("source_lng")
    if src and lat is None:
        lat, lng = src.lat, src.lng
    if lat is None or lng is None:
        errors["source_lat"] = "Source geolocation is required (capture or select an authorised location)"
    elif not (-90 <= float(lat) <= 90 and -180 <= float(lng) <= 180):
        errors["source_lat"] = "Invalid coordinates"
    if errors:
        raise ValidationError("Please correct the highlighted fields", details=errors)
    return commodity, variety, q, src, lat, lng


def create_lot(farmer, data, actor, submit=False):
    if farmer.status != "APPROVED":
        raise ValidationError("Your farmer registration must be approved by the APMC before registering produce")
    commodity, variety, q, src, lat, lng = _validate(data, farmer)
    lot = ProduceLot(
        lot_no=next_id("lot", farmer.apmc.code + "-" + utcnow().strftime("%y")),
        farmer_id=farmer.id, apmc_id=int(data.get("apmc_id") or farmer.apmc_id), commodity_id=commodity.id,
        variety_id=variety.id if variety else None, declared_qty=q, unit=commodity.unit,
        bags_count=data.get("bags_count"), packaging_type=data.get("packaging_type"),
        harvest_date=data.get("harvest_date"), expected_sale_date=data.get("expected_sale_date"),
        expected_arrival_date=data.get("expected_arrival_date"),
        source_location_id=src.id if src else None, landholding_id=data.get("landholding_id"),
        source_lat=float(lat), source_lng=float(lng), source_address=data.get("source_address") or (src.address if src else None),
        storage_condition=data.get("storage_condition"), expected_price=data.get("expected_price"),
        farmer_notes=data.get("farmer_notes"), status=L.DRAFT,
    )
    db.session.add(lot)
    db.session.flush()
    db.session.add(LotStatusHistory(lot_id=lot.id, from_status=None, to_status=L.DRAFT,
                                    actor_id=getattr(actor, "id", None), note="Lot created", created_at=utcnow()))
    audit_service.log("lot_created", "RECORD", lot, new=lot)
    if submit:
        submit_lot(lot, actor)
    return lot


def update_lot(lot, data, actor):
    if lot.status not in EDITABLE:
        raise ValidationError(f"Lot cannot be edited in status {lot.status}")
    commodity, variety, q, src, lat, lng = _validate(data, lot.farmer)
    old = lot.to_dict()
    lot.commodity_id, lot.variety_id, lot.declared_qty, lot.unit = commodity.id, variety.id if variety else None, q, commodity.unit
    for f in ("bags_count", "packaging_type", "harvest_date", "expected_sale_date", "expected_arrival_date",
              "storage_condition", "expected_price", "farmer_notes", "landholding_id"):
        if f in data:
            setattr(lot, f, data.get(f))
    lot.source_location_id = src.id if src else None
    lot.source_lat, lot.source_lng = float(lat), float(lng)
    lot.source_address = data.get("source_address") or lot.source_address
    audit_service.log("lot_updated", "RECORD", lot, old=old, new=lot, changes=audit_service.model_changes(lot))
    return lot


def submit_lot(lot, actor):
    if lot.status not in EDITABLE:
        raise ValidationError(f"Lot in status {lot.status} cannot be submitted")
    if lot.status == L.REJECTED:
        lot.resubmission_count = (lot.resubmission_count or 0) + 1
        lot.rejection_reason = None
    lot.submitted_at = utcnow()
    target = L.SUBMITTED
    set_status(lot, target, actor, "Submitted for APMC verification" if lot.resubmission_count == 0
               else f"Resubmitted (#{lot.resubmission_count})")
    if not settings_service.get("workflow.require_lot_verification"):
        set_status(lot, L.VERIFIED, None, "Auto-verified (workflow setting)")
    audit_service.log("lot_submitted", "RECORD", lot)
    if lot.farmer.user:
        notification_service.notify(lot.farmer.user, "lot.submitted", {
            "lot_no": lot.lot_no, "commodity": lot.commodity.name, "qty": lot.declared_qty, "unit": lot.unit},
            link=f"/lots/{lot.id}")
    from app.utils.permissions import Role

    notification_service.notify_role(Role.APMC_OFFICER, "lot.submitted", {
        "lot_no": lot.lot_no, "commodity": lot.commodity.name, "qty": lot.declared_qty, "unit": lot.unit},
        link=f"/lots/{lot.id}", apmc_id=lot.apmc_id)
    return lot


def verify_lot(lot, actor, checklist: dict, remarks=None):
    """APMC verification (doc 7.2). All checklist items must be confirmed."""
    if not actor.can("lot.verify"):
        raise PermissionDenied("Not authorised to verify lots")
    if lot.status != L.SUBMITTED:
        raise ValidationError("Only submitted lots can be verified")
    missing = [label for key, label in VERIFICATION_CHECKLIST if not checklist.get(key)]
    if missing:
        raise ValidationError("All verification checks must be confirmed", details={"missing": missing})
    farmer = lot.farmer
    if farmer.status != "APPROVED":
        raise ValidationError("Farmer is not approved")
    from app.services import kyc_service

    if not kyc_service.has_verified(farmer, ["AADHAAR", "FARMER_ID", "VOTER", "PAN"]):
        raise ValidationError("Farmer has no verified government ID on record")
    if lot.source_location and lot.source_location.status != "APPROVED":
        raise ValidationError("Source location must be authorised before verification")
    lot.verified_by_id = actor.id
    lot.verified_at = utcnow()
    lot.verification_checklist = {**{k: bool(checklist.get(k)) for k, _ in VERIFICATION_CHECKLIST},
                                  "remarks": remarks}
    set_status(lot, L.VERIFIED, actor, remarks or "Verified by APMC")
    audit_service.log("lot_verified", "APPROVAL", lot, remarks=remarks)
    if farmer.user:
        notification_service.notify(farmer.user, "lot.verified", {"lot_no": lot.lot_no}, link=f"/lots/{lot.id}")
    return lot


def reject_lot(lot, actor, reason):
    if not actor.can("lot.verify"):
        raise PermissionDenied("Not authorised")
    if lot.status not in (L.SUBMITTED, L.VERIFIED, L.INSPECTION_SCHEDULED, L.INSPECTED):
        raise ValidationError(f"Lot in status {lot.status} cannot be rejected")
    if not reason:
        raise ValidationError("Rejection reason is required")
    lot.rejection_reason = reason
    set_status(lot, L.REJECTED, actor, reason)
    for sch in lot.schedules.filter_by(status="SCHEDULED"):
        sch.status = "CANCELLED"
    audit_service.log("lot_rejected", "APPROVAL", lot, remarks=reason)
    if lot.farmer.user:
        notification_service.notify(lot.farmer.user, "lot.rejected", {"lot_no": lot.lot_no, "reason": reason},
                                    link=f"/lots/{lot.id}")
    return lot


def withdraw_lot(lot, actor, reason=None):
    if lot.status not in (L.DRAFT, L.SUBMITTED, L.VERIFIED, L.INSPECTION_SCHEDULED, L.REJECTED):
        raise ValidationError("Lot can no longer be withdrawn")
    set_status(lot, L.WITHDRAWN, actor, reason or "Withdrawn by farmer")
    audit_service.log("lot_withdrawn", "RECORD", lot, remarks=reason)
    return lot


def schedule_inspection(lot, inspector, when, actor, mode="PHYSICAL", notes=None):
    from app.utils.permissions import Role

    if lot.status not in (L.VERIFIED, L.INSPECTION_SCHEDULED):
        raise ValidationError("Lot must be VERIFIED before scheduling inspection")
    if inspector.role not in (Role.INSPECTOR, Role.APMC_OFFICER):
        raise ValidationError("Selected user is not an inspector")
    if when is None or when < utcnow().replace(second=0, microsecond=0) - __import__("datetime").timedelta(minutes=5):
        raise ValidationError("Inspection time must be in the future")
    # conflict: same inspector within 1 hour
    from datetime import timedelta

    clash = InspectionSchedule.query.filter(
        InspectionSchedule.inspector_id == inspector.id, InspectionSchedule.status == "SCHEDULED",
        InspectionSchedule.scheduled_at.between(when - timedelta(minutes=59), when + timedelta(minutes=59))).first()
    if clash:
        raise ValidationError(f"Inspector already has an inspection at {clash.scheduled_at:%d-%m %H:%M} (lot {clash.lot.lot_no})")
    for old in lot.schedules.filter_by(status="SCHEDULED"):
        old.status = "CANCELLED"
    sch = InspectionSchedule(lot_id=lot.id, inspector_id=inspector.id, scheduled_at=when, mode=mode,
                             scheduled_by_id=actor.id, notes=notes)
    db.session.add(sch)
    set_status(lot, L.INSPECTION_SCHEDULED, actor, f"Inspection {when:%d-%m-%Y %H:%M} by {inspector.full_name}")
    audit_service.log("inspection_scheduled", "RECORD", lot)
    ctx = {"lot_no": lot.lot_no, "when": f"{when:%d-%m-%Y %H:%M}", "mode": mode}
    notification_service.notify([u for u in (lot.farmer.user, inspector) if u], "inspection.scheduled", ctx,
                                link=f"/lots/{lot.id}")
    return sch


def visible_lots_query(user):
    from app.utils.permissions import Role

    q = ProduceLot.query
    if user.role == Role.FARMER:
        f = user.party
        return q.filter(ProduceLot.farmer_id == (f.id if f else -1))
    if user.role in Role.STAFF and user.role != Role.ADMIN and user.apmc_id:
        return q.filter(ProduceLot.apmc_id == user.apmc_id)
    return q

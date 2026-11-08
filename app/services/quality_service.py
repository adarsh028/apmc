"""Module 8 - Weighment & quality inspection, lab tests, re-test/appeal, weighbridge ingestion."""
import uuid
from datetime import datetime

from app.extensions import db
from app.models.commodity import Grade, QualityParameter
from app.models.produce import LotStatus
from app.models.quality import Inspection, InspectionReading, LabTest, QualityAppeal, WeighbridgeTicket
from app.services import audit_service, ledger_service, notification_service
from app.services.errors import PermissionDenied, ValidationError
from app.utils.crypto import canonical_json, sha256_hex, sign
from app.utils.helpers import qty, utcnow
from app.utils.ids import next_id

KG_PER_UNIT = {"QTL": 100, "KG": 1, "MT": 1000}


def compute_grade(commodity, readings: dict):
    """Best (lowest rank) grade whose every spec is satisfied. readings: {param_code: value}.
    Returns (grade|None, failures dict)."""
    params = {p.id: p for p in commodity.parameters}
    failures = {}
    for grade in commodity.grades.order_by(Grade.rank.asc()):
        ok = True
        reasons = []
        for spec in grade.specs:
            p = params.get(spec.parameter_id)
            if p is None:
                continue
            v = readings.get(p.code)
            if v is None:
                if p.mandatory and not p.lab_only:
                    ok = False
                    reasons.append(f"{p.name} missing")
                continue
            if (p.higher_is_better and v < spec.limit_value) or (not p.higher_is_better and v > spec.limit_value):
                ok = False
                reasons.append(f"{p.name} {v}{p.unit} vs limit {spec.limit_value}{p.unit}")
        if ok and grade.code != "REJECT":
            return grade, failures
        failures[grade.code] = reasons
    return None, failures


def start_inspection(lot, inspector, schedule=None, retest_of=None):
    if lot.status not in (LotStatus.INSPECTION_SCHEDULED, LotStatus.VERIFIED) and retest_of is None:
        raise ValidationError(f"Lot in status {lot.status} is not ready for inspection")
    if not inspector.can("inspection.perform"):
        raise PermissionDenied("Not authorised to perform inspections")
    existing = Inspection.query.filter_by(lot_id=lot.id, status="DRAFT").first()
    if existing:
        return existing
    insp = Inspection(report_no=next_id("inspection", lot.apmc.code + "-" + utcnow().strftime("%y")),
                      lot_id=lot.id, inspector_id=inspector.id, schedule_id=schedule.id if schedule else None,
                      is_retest=retest_of is not None, parent_inspection_id=retest_of.id if retest_of else None,
                      weight_unit=lot.unit, packaging_type=lot.packaging_type, bags_count=lot.bags_count,
                      storage_condition=lot.storage_condition, status="DRAFT")
    db.session.add(insp)
    db.session.flush()
    audit_service.log("inspection_started", "RECORD", insp)
    return insp


def record(insp, data, inspector):
    """Save weighment + readings; computes net weight and grade."""
    if insp.status not in ("DRAFT", "REJECTED"):
        raise ValidationError("Inspection already submitted")
    if insp.inspector_id != inspector.id and not inspector.can("inspection.approve"):
        raise PermissionDenied("Only the assigned inspector may edit this report")
    lot = insp.lot
    ticket = None
    if data.get("weighbridge_ticket_id"):
        ticket = db.session.get(WeighbridgeTicket, int(data["weighbridge_ticket_id"]))
        if not ticket or (ticket.lot_id and ticket.lot_id != lot.id) or (ticket.used and insp.weighbridge_ticket_id != ticket.id):
            raise ValidationError("Invalid or already used weighbridge ticket")
        per = KG_PER_UNIT.get(lot.unit, 100)
        gross, tare = qty(float(ticket.gross_kg) / per), qty(float(ticket.tare_kg) / per)
        insp.weight_source = "WEIGHBRIDGE"
        insp.weighbridge_ticket_id = ticket.id
        ticket.used = True
        ticket.lot_id = lot.id
    else:
        gross, tare = qty(data.get("gross_weight")), qty(data.get("tare_weight"))
        insp.weight_source = "MANUAL"
    if gross <= 0:
        raise ValidationError("Gross weight must be positive", details={"gross_weight": "required"})
    if tare < 0 or tare >= gross:
        raise ValidationError("Tare weight must be less than gross weight", details={"tare_weight": "invalid"})
    insp.gross_weight, insp.tare_weight, insp.net_weight = gross, tare, gross - tare
    declared = float(lot.declared_qty)
    variance = abs(float(insp.net_weight) - declared) / declared * 100 if declared else 0
    for f in ("bags_count", "packaging_type", "storage_condition", "remarks", "location_label"):
        if f in data and data.get(f) not in (None, ""):
            setattr(insp, f, data.get(f))
    insp.variety_verified = bool(data.get("variety_verified", True))
    if data.get("lat") is not None:
        insp.lat, insp.lng = float(data["lat"]), float(data["lng"])
    insp.inspected_at = utcnow()

    params = {p.code: p for p in lot.commodity.parameters}
    readings = {}
    insp.readings.clear()
    db.session.flush()
    for code, p in params.items():
        raw = data.get(f"param_{code}")
        if raw in (None, ""):
            if p.mandatory and not p.lab_only:
                raise ValidationError(f"{p.name} reading is required", details={f"param_{code}": "required"})
            continue
        try:
            v = float(raw)
        except ValueError as exc:
            raise ValidationError(f"{p.name} must be numeric") from exc
        if (p.min_value is not None and v < p.min_value) or (p.max_value is not None and v > p.max_value):
            raise ValidationError(f"{p.name} {v} outside valid range {p.min_value}-{p.max_value}")
        readings[code] = v
        insp.readings.append(InspectionReading(parameter_id=p.id, value=v, source="FIELD"))
    # merge completed lab results
    for lt in insp.lab_tests.filter_by(status="COMPLETED"):
        for code, v in (lt.results or {}).items():
            if code in params:
                readings[code] = float(v)
                if not any(r.parameter_id == params[code].id for r in insp.readings):
                    insp.readings.append(InspectionReading(parameter_id=params[code].id, value=float(v), source="LAB"))
    grade, failures = compute_grade(lot.commodity, readings)
    insp.computed_grade_id = grade.id if grade else None
    override = data.get("final_grade_id")
    if override and (not grade or int(override) != grade.id):
        g = db.session.get(Grade, int(override))
        if not g or g.commodity_id != lot.commodity_id:
            raise ValidationError("Invalid grade override")
        if not data.get("grade_override_reason"):
            raise ValidationError("Reason required when overriding the computed grade")
        insp.final_grade_id = g.id
        insp.grade_override_reason = data["grade_override_reason"]
    else:
        insp.final_grade_id = insp.computed_grade_id
        insp.grade_override_reason = None
    insp.result = "PASS" if insp.final_grade_id and insp.variety_verified else "FAIL"
    insp.remarks = (insp.remarks or "")
    if variance > 10:
        insp.remarks = (insp.remarks + f" | Net weight differs from declared by {variance:.1f}%").strip(" |")
    db.session.flush()
    return insp, failures


def _report_payload(insp):
    return {
        "report_no": insp.report_no, "lot_no": insp.lot.lot_no, "inspector": insp.inspector.username,
        "gross": str(insp.gross_weight), "tare": str(insp.tare_weight), "net": str(insp.net_weight),
        "unit": insp.weight_unit, "grade": insp.final_grade.code if insp.final_grade else None,
        "result": insp.result, "readings": {r.parameter.code: r.value for r in insp.readings},
        "inspected_at": insp.inspected_at.isoformat(timespec="seconds") if insp.inspected_at else None,
        "geo": [insp.lat, insp.lng],
    }


def submit(insp, inspector):
    """Inspector digitally signs and submits the report."""
    if insp.status not in ("DRAFT", "REJECTED"):
        raise ValidationError("Already submitted")
    if insp.net_weight is None or insp.result is None:
        raise ValidationError("Record weighment and quality readings first")
    if insp.inspector_id != inspector.id:
        raise PermissionDenied("Only the assigned inspector may sign the report")
    canon = canonical_json(_report_payload(insp))
    insp.report_hash = sha256_hex(canon)
    insp.inspector_signature, _ = sign(canon, "inspector")
    insp.status = "SUBMITTED"
    insp.submitted_at = utcnow()
    for sch in insp.lot.schedules.filter_by(status="SCHEDULED"):
        sch.status = "DONE"
    audit_service.log("inspection_submitted", "RECORD", insp, new=_report_payload(insp))
    return insp


def approve(insp, approver, remarks=None):
    from app.services import produce_service

    if not approver.can("inspection.approve"):
        raise PermissionDenied("Not authorised to approve inspections")
    if insp.status != "SUBMITTED":
        raise ValidationError("Only submitted reports can be approved")
    if approver.id == insp.inspector_id:
        raise ValidationError("Maker-checker: an inspector cannot approve their own report")
    lot = insp.lot
    insp.status = "APPROVED"
    insp.approved_by_id = approver.id
    insp.approved_at = utcnow()
    if insp.result == "PASS":
        insp.certificate_no = insp.report_no.replace("QIR", "QC")
    lot.net_qty = insp.net_weight
    lot.grade_id = insp.final_grade_id
    if lot.actual_arrival_date is None:
        lot.actual_arrival_date = utcnow().date()
    if insp.is_retest:
        # supersede earlier approved inspections; update seal if lot already sealed? (only before seal)
        pass
    produce_service.set_status(lot, LotStatus.INSPECTED if insp.result == "PASS" else LotStatus.REJECTED, approver,
                               f"Inspection {insp.report_no}: {insp.result}")
    if insp.result == "FAIL":
        lot.rejection_reason = f"Failed quality inspection {insp.report_no}"
    ledger_service.anchor("INSPECTION_APPROVED", "inspection", insp.report_no,
                          {"report_no": insp.report_no, "report_hash": insp.report_hash, "result": insp.result})
    audit_service.log("inspection_approved", "APPROVAL", insp, remarks=remarks)
    if lot.farmer.user:
        notification_service.notify(lot.farmer.user, "inspection.completed", {
            "lot_no": lot.lot_no, "net": insp.net_weight, "unit": insp.weight_unit,
            "grade": insp.final_grade.code if insp.final_grade else "-", "result": insp.result},
            link=f"/lots/{lot.id}")
    return insp


def reject(insp, approver, reason):
    if not approver.can("inspection.approve"):
        raise PermissionDenied("Not authorised")
    if insp.status != "SUBMITTED":
        raise ValidationError("Only submitted reports can be sent back")
    if not reason:
        raise ValidationError("Reason is required")
    insp.status = "REJECTED"
    insp.rejection_reason = reason
    insp.inspector_signature = None
    audit_service.log("inspection_returned", "APPROVAL", insp, remarks=reason)
    notification_service.notify(insp.inspector, "inspection.completed", {
        "lot_no": insp.lot.lot_no, "net": insp.net_weight, "unit": insp.weight_unit, "grade": "-",
        "result": f"RETURNED: {reason}"}, link=f"/quality/inspections/{insp.id}")
    return insp


# ------------------------------------------------------------------ lab tests
def request_lab_test(insp, user, parameter_codes, lab_name=None):
    if not parameter_codes:
        raise ValidationError("Select at least one parameter")
    valid = {p.code for p in insp.lot.commodity.parameters}
    bad = [c for c in parameter_codes if c not in valid]
    if bad:
        raise ValidationError(f"Unknown parameters: {', '.join(bad)}")
    lt = LabTest(lab_ref=next_id("lab", utcnow().strftime("%Y")), inspection_id=insp.id, requested_by_id=user.id,
                 lab_name=lab_name or "APMC Quality Lab", parameters=parameter_codes,
                 sample_id="SMP-" + uuid.uuid4().hex[:8].upper())
    db.session.add(lt)
    audit_service.log("lab_test_requested", "RECORD", lt)
    return lt


def receive_sample(lt, user):
    if lt.status != "REQUESTED":
        raise ValidationError("Sample already received")
    lt.status = "SAMPLE_RECEIVED"
    return lt


def complete_lab_test(lt, user, results: dict, remarks=None):
    if lt.status not in ("REQUESTED", "SAMPLE_RECEIVED"):
        raise ValidationError("Lab test already closed")
    params = {p.code: p for p in lt.inspection.lot.commodity.parameters}
    clean = {}
    for code in lt.parameters:
        if code not in results or results[code] in (None, ""):
            raise ValidationError(f"Result for {code} is required")
        v = float(results[code])
        p = params[code]
        if (p.min_value is not None and v < p.min_value) or (p.max_value is not None and v > p.max_value):
            raise ValidationError(f"{p.name} out of range")
        clean[code] = v
    lt.results = clean
    lt.status = "COMPLETED"
    lt.completed_at = utcnow()
    lt.remarks = remarks
    lt.certificate_hash = sha256_hex(canonical_json({"lab_ref": lt.lab_ref, "results": clean}))
    audit_service.log("lab_test_completed", "RECORD", lt, new={"results": clean})
    return lt


# ------------------------------------------------------------------ re-test / appeal
def raise_appeal(insp, user, kind, reason):
    if kind not in ("RETEST", "APPEAL"):
        raise ValidationError("Invalid request type")
    if insp.status != "APPROVED":
        raise ValidationError("Only approved inspection results can be appealed")
    lot = insp.lot
    if lot.status not in (LotStatus.INSPECTED, LotStatus.REJECTED):
        raise ValidationError("Appeal is only possible before the lot is sealed")
    if user.role == "farmer" and (not lot.farmer.user or lot.farmer.user_id != user.id):
        raise PermissionDenied("Not your lot")
    if QualityAppeal.query.filter_by(inspection_id=insp.id, status="OPEN").first():
        raise ValidationError("An appeal is already pending for this inspection")
    if not reason or len(reason) < 10:
        raise ValidationError("Please describe the reason (min 10 characters)")
    ap = QualityAppeal(inspection_id=insp.id, lot_id=lot.id, raised_by_id=user.id, kind=kind, reason=reason)
    db.session.add(ap)
    audit_service.log("quality_appeal_raised", "RECORD", ap, remarks=reason)
    return ap


def decide_appeal(ap, officer, accept: bool, decision, new_inspector=None):
    from app.services import produce_service

    if not officer.can("inspection.approve"):
        raise PermissionDenied("Not authorised")
    if ap.status != "OPEN":
        raise ValidationError("Appeal already decided")
    if not decision:
        raise ValidationError("Decision text required")
    ap.decision = decision
    ap.decided_by_id = officer.id
    ap.decided_at = utcnow()
    if accept:
        ap.status = "ACCEPTED"
        lot = ap.lot
        produce_service.set_status(lot, LotStatus.VERIFIED, officer, f"{ap.kind} accepted - re-inspection")
        inspector = new_inspector or ap.inspection.inspector
        new = start_inspection(lot, inspector, retest_of=ap.inspection)
        ap.new_inspection_id = new.id
    else:
        ap.status = "REJECTED"
    audit_service.log("quality_appeal_decided", "APPROVAL", ap, remarks=decision)
    return ap


# ------------------------------------------------------------------ weighbridge
def ingest_weighbridge(device_id, gross_kg, tare_kg, captured_at=None, vehicle=None, lot=None, signature=None):
    gross_kg, tare_kg = float(gross_kg), float(tare_kg)
    if gross_kg <= 0 or tare_kg < 0 or tare_kg >= gross_kg:
        raise ValidationError("Invalid weighbridge reading")
    if isinstance(captured_at, str):
        captured_at = datetime.fromisoformat(captured_at)
    t = WeighbridgeTicket(ticket_no=next_id("weighbridge", utcnow().strftime("%y%m")), device_id=device_id,
                          lot_id=lot.id if lot else None, vehicle_reg_no=vehicle, gross_kg=gross_kg, tare_kg=tare_kg,
                          net_kg=gross_kg - tare_kg, captured_at=captured_at or utcnow(), signature=signature)
    db.session.add(t)
    db.session.flush()
    return t


def parameters_for(commodity):
    return commodity.parameters.order_by(QualityParameter.id).all()

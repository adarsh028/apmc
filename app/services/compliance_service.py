"""Module 21 - Compliance & regulatory: rule engine, automated/manual checks, show-cause notices, audits."""
from datetime import date, timedelta

from app.extensions import db
from app.models.governance import ComplianceCheck, ComplianceRule, RegulatoryAudit, ShowCauseNotice
from app.services import audit_service, notification_service
from app.services.errors import PermissionDenied, ValidationError
from app.utils.helpers import utcnow
from app.utils.ids import next_id

SEVERITY_DUE_DAYS = {"CRITICAL": 2, "HIGH": 7, "MEDIUM": 15, "LOW": 30}

DEFAULT_RULES = [
    # code, name, entity, check_type, severity, description, checklist
    ("CR-BUY-LIC", "Buyer trader licence valid", "buyer", "BUYER_LICENCE_VALID", "HIGH",
     "Every approved buyer must hold a valid APMC trader licence.", None),
    ("CR-BUY-KYC", "Buyer KYC verified", "buyer", "BUYER_KYC", "HIGH",
     "Approved buyers must have verified PAN/GSTIN KYC.", None),
    ("CR-DRV-DL", "Driver licence valid", "driver", "DRIVER_DL_VALID", "HIGH",
     "Approved drivers must hold a valid driving licence.", None),
    ("CR-VEH-DOC", "Vehicle documents valid", "vehicle", "VEHICLE_DOCS_VALID", "HIGH",
     "Approved vehicles must have valid insurance, fitness and permit.", None),
    ("CR-TRN-ACT", "Transporter approved & active", "transporter", "TRANSPORTER_APPROVED_ACTIVE", "MEDIUM",
     "Transporters with active shipments must be approved.", None),
    ("CR-FRM-BANK", "Farmer bank account verified", "farmer", "FARMER_BANK_VERIFIED", "MEDIUM",
     "Approved farmers must have a verified bank account for settlement.", None),
    ("CR-FEE-COL", "Market fee collected", "order", "MARKET_FEE_COLLECTED", "HIGH",
     "Settled orders must have the APMC fee settlement paid in full as per the fee snapshot.", None),
    ("CR-SEAL-INT", "Seal integrity", "seal", "SEAL_INTEGRITY", "CRITICAL",
     "Every digital seal must pass hash and signature verification.", None),
    ("CR-DSP-PAY", "No dispatch without payment", "seal", "DISPATCH_WITHOUT_PAYMENT", "CRITICAL",
     "No seal may reach DISPATCHED without a successful escrowed payment.", None),
    ("CR-INS-MC", "Inspection maker-checker", "inspection", "INSPECTION_MAKER_CHECKER", "HIGH",
     "Approved inspections must be approved by someone other than the inspector.", None),
    ("CR-STL-DLY", "Timely settlement", "order", "SETTLEMENT_DELAY", "MEDIUM",
     "Delivered orders must be settled within 48 hours.", None),
    ("CR-YARD-INS", "Market yard inspection checklist", "apmc", "MANUAL", "LOW",
     "Periodic physical inspection of market yard operations.",
     ["Weighbridges calibrated and certificates displayed", "Fee schedule displayed at gate",
      "Grievance register available", "Seal label stock reconciled", "CCTV at dispatch gate functional"]),
]


# ------------------------------------------------------------------ automated check functions
# each returns iterable of (entity_type, entity_id, entity_ref, passed: bool, details, violation_type, apmc_id)
def _buyer_licence(apmc_id):
    from app.models.buyer import Buyer

    q = Buyer.query.filter_by(status="APPROVED")
    if apmc_id:
        q = q.filter_by(apmc_id=apmc_id)
    for b in q:
        ok = b.licence_valid()
        yield ("buyer", b.id, b.buyer_code, ok,
               f"Licence {b.licence_no or '-'} valid to {b.licence_valid_to or '-'}", None if ok else "LICENCE_EXPIRED",
               b.apmc_id)


def _buyer_kyc(apmc_id):
    from app.models.buyer import Buyer
    from app.services import kyc_service

    q = Buyer.query.filter_by(status="APPROVED")
    if apmc_id:
        q = q.filter_by(apmc_id=apmc_id)
    for b in q:
        ok = kyc_service.has_verified(b, ["PAN", "GSTIN"])
        yield ("buyer", b.id, b.buyer_code, ok, "PAN/GSTIN verified" if ok else "No current verified PAN/GSTIN",
               None if ok else "KYC_MISSING", b.apmc_id)


def _driver_dl(apmc_id):
    from app.models.transport import Driver, Transporter

    q = Driver.query.join(Transporter).filter(Driver.status == "APPROVED")
    if apmc_id:
        q = q.filter(Transporter.apmc_id == apmc_id)
    for d in q:
        ok = d.documents_valid()
        yield ("driver", d.id, d.code, ok, f"DL {d.dl_number} valid to {d.dl_valid_to}",
               None if ok else "DL_EXPIRED", d.transporter.apmc_id)


def _vehicle_docs(apmc_id):
    from app.models.transport import Transporter, Vehicle

    q = Vehicle.query.join(Transporter).filter(Vehicle.status == "APPROVED")
    if apmc_id:
        q = q.filter(Transporter.apmc_id == apmc_id)
    for v in q:
        issues = v.document_issues()
        yield ("vehicle", v.id, v.reg_no, not issues, ", ".join(issues) or "All documents valid",
               "VEHICLE_DOCS_EXPIRED" if issues else None, v.transporter.apmc_id)


def _transporter_active(apmc_id):
    from app.models.shipment import Shipment, ShipmentStatus
    from app.models.transport import Transporter

    q = Transporter.query
    if apmc_id:
        q = q.filter_by(apmc_id=apmc_id)
    for t in q:
        active = Shipment.query.filter(Shipment.transporter_id == t.id,
                                       Shipment.status.in_(ShipmentStatus.ACTIVE)).count()
        if not active and t.status == "APPROVED":
            continue
        ok = t.status == "APPROVED" or not active
        yield ("transporter", t.id, t.code, ok, f"Status {t.status}, {active} active shipment(s)",
               None if ok else "UNAPPROVED_TRANSPORTER_IN_USE", t.apmc_id)


def _farmer_bank(apmc_id):
    from app.models.farmer import BankAccount, Farmer

    q = Farmer.query.filter_by(status="APPROVED")
    if apmc_id:
        q = q.filter_by(apmc_id=apmc_id)
    for f in q:
        ok = BankAccount.query.filter_by(owner_type="farmer", owner_id=f.id, verified=True).first() is not None
        yield ("farmer", f.id, f.farmer_code, ok, "Verified bank account on record" if ok else "No verified bank account",
               None if ok else "BANK_NOT_VERIFIED", f.apmc_id)


def _fee_collected(apmc_id):
    from app.models.payment import Settlement
    from app.models.sale import SaleOrder

    q = SaleOrder.query.filter_by(status="SETTLED")
    if apmc_id:
        q = q.filter_by(apmc_id=apmc_id)
    for o in q:
        expected = float(o.market_fee or 0) + float(o.statutory_charges or 0) + float(o.gst_on_fee or 0)
        s = Settlement.query.filter_by(order_id=o.id, beneficiary_type="APMC", status="PAID").first()
        fee_paid = 0.0
        if s and s.breakdown:
            fee_paid = sum(float(s.breakdown.get(k) or 0) for k in ("market_fee", "cess", "gst"))
        ok = s is not None and abs(fee_paid - expected) < 0.05
        yield ("order", o.id, o.order_no, ok, f"Expected fee {expected:.2f}, settled {fee_paid:.2f}",
               None if ok else "FEE_SHORT_COLLECTED", o.apmc_id)


def _seal_integrity(apmc_id):
    from app.models.seal import Seal
    from app.services import seal_service

    q = Seal.query
    if apmc_id:
        q = q.filter_by(apmc_id=apmc_id)
    for s in q:
        r = seal_service.integrity(s)
        yield ("seal", s.id, s.seal_id, r["ok"],
               f"hash {'OK' if r['hash_ok'] else 'MISMATCH'}, signature {'OK' if r['signature_ok'] else 'INVALID'}",
               None if r["ok"] else "SEAL_TAMPERED", s.apmc_id)


def _dispatch_without_payment(apmc_id):
    from app.models.payment import Payment
    from app.models.sale import SaleOrder
    from app.models.seal import Seal, SealEvent

    q = Seal.query.join(SealEvent, SealEvent.seal_id == Seal.id).filter(SealEvent.to_status == "DISPATCHED").distinct()
    if apmc_id:
        q = q.filter(Seal.apmc_id == apmc_id)
    for s in q:
        ev = SealEvent.query.filter_by(seal_id=s.id, to_status="DISPATCHED").order_by(SealEvent.id).first()
        order = SaleOrder.query.filter_by(seal_id=s.id).order_by(SaleOrder.id.desc()).first()
        pay = Payment.query.filter(Payment.order_id == (order.id if order else -1),
                                   Payment.status.in_(["SUCCESS", "REFUNDED"]),
                                   Payment.paid_at <= ev.created_at).first() if order else None
        ok = pay is not None
        yield ("seal", s.id, s.seal_id, ok, f"Payment {pay.txn_no} before dispatch" if ok else
               "Dispatched without a successful payment", None if ok else "UNPAID_DISPATCH", s.apmc_id)


def _maker_checker(apmc_id):
    from app.models.produce import ProduceLot
    from app.models.quality import Inspection

    q = Inspection.query.join(ProduceLot).filter(Inspection.status == "APPROVED")
    if apmc_id:
        q = q.filter(ProduceLot.apmc_id == apmc_id)
    for i in q:
        ok = i.approved_by_id is not None and i.approved_by_id != i.inspector_id
        yield ("inspection", i.id, i.report_no, ok, "Approved by a different officer" if ok else
               "Inspector approved own report", None if ok else "MAKER_CHECKER_BREACH", i.lot.apmc_id)


def _settlement_delay(apmc_id):
    from app.models.sale import SaleOrder
    from app.models.shipment import Shipment

    q = SaleOrder.query.filter(SaleOrder.status.in_(["DELIVERED", "SETTLED"]))
    if apmc_id:
        q = q.filter_by(apmc_id=apmc_id)
    for o in q:
        sh = Shipment.query.filter(Shipment.order_id == o.id, Shipment.delivered_at.isnot(None)).first()
        if not sh:
            continue
        end = o.settled_at or utcnow()
        hours = (end - sh.delivered_at).total_seconds() / 3600
        ok = hours <= 48
        yield ("order", o.id, o.order_no, ok, f"{hours:.1f} h from delivery to settlement",
               None if ok else "SETTLEMENT_DELAYED", o.apmc_id)


CHECKS = {
    "BUYER_LICENCE_VALID": _buyer_licence,
    "BUYER_KYC": _buyer_kyc,
    "DRIVER_DL_VALID": _driver_dl,
    "VEHICLE_DOCS_VALID": _vehicle_docs,
    "TRANSPORTER_APPROVED_ACTIVE": _transporter_active,
    "FARMER_BANK_VERIFIED": _farmer_bank,
    "MARKET_FEE_COLLECTED": _fee_collected,
    "SEAL_INTEGRITY": _seal_integrity,
    "DISPATCH_WITHOUT_PAYMENT": _dispatch_without_payment,
    "INSPECTION_MAKER_CHECKER": _maker_checker,
    "SETTLEMENT_DELAY": _settlement_delay,
}

ENTITY_TYPES = ["buyer", "driver", "vehicle", "transporter", "farmer", "order", "seal", "inspection", "apmc", "shipment"]


def ensure_default_rules():
    n = 0
    for code, name, et, ct, sev, desc, checklist in DEFAULT_RULES:
        if ComplianceRule.query.filter_by(code=code).first():
            continue
        db.session.add(ComplianceRule(code=code, name=name, entity_type=et, check_type=ct, severity=sev,
                                      description=desc, checklist=checklist, active=True))
        n += 1
    db.session.flush()
    return n


def _responsible_officer(apmc_id):
    from app.models.identity import User
    from app.utils.permissions import Role

    q = User.query.filter_by(role=Role.APMC_OFFICER, is_active_flag=True)
    if apmc_id:
        q = q.filter((User.apmc_id == apmc_id) | (User.apmc_id.is_(None)))
    return q.order_by(User.id).first()


def _record(rule, entity_type, entity_id, entity_ref, passed, details, violation, apmc_id, actor=None, answers=None,
            audit=None):
    officer = _responsible_officer(apmc_id) if not passed else None
    chk = ComplianceCheck(check_no=next_id("compliance", utcnow().strftime("%Y")), apmc_id=apmc_id, rule_id=rule.id,
                          entity_type=entity_type, entity_id=entity_id or 0, entity_ref=entity_ref,
                          result="PASS" if passed else "FAIL", violation_type=violation,
                          severity=None if passed else rule.severity, details=(details or "")[:500],
                          checklist_answers=answers, checked_by_id=getattr(actor, "id", None), checked_at=utcnow(),
                          closure_status="NA" if passed else "OPEN",
                          responsible_officer_id=officer.id if officer else None,
                          due_date=None if passed else date.today() + timedelta(days=SEVERITY_DUE_DAYS.get(rule.severity, 15)),
                          audit_id=audit.id if audit else None)
    db.session.add(chk)
    return chk


def run_automated_checks(apmc_id=None, actor=None, rule_ids=None, audit=None):
    """Run all active automated rules. Avoids duplicating an already-open failure for the same entity."""
    ensure_default_rules()
    q = ComplianceRule.query.filter(ComplianceRule.active.is_(True), ComplianceRule.check_type != "MANUAL")
    if rule_ids:
        q = q.filter(ComplianceRule.id.in_(rule_ids))
    summary = {"rules": 0, "checked": 0, "passed": 0, "failed": 0, "new_violations": 0}
    for rule in q:
        fn = CHECKS.get(rule.check_type)
        if fn is None:
            continue
        summary["rules"] += 1
        for et, eid, ref, ok, details, violation, ent_apmc in fn(apmc_id):
            summary["checked"] += 1
            if ok:
                summary["passed"] += 1
                # auto-close previously open failures that are now compliant
                for open_chk in ComplianceCheck.query.filter_by(rule_id=rule.id, entity_type=et, entity_id=eid,
                                                                result="FAIL", closure_status="OPEN"):
                    open_chk.closure_status = "CLOSED"
                    open_chk.closed_at = utcnow()
                    open_chk.corrective_action = (open_chk.corrective_action or "") + " [auto-closed: now compliant]"
                # record PASS evidence: always inside an audit, otherwise at most once per entity per 24h
                recent = ComplianceCheck.query.filter(
                    ComplianceCheck.rule_id == rule.id, ComplianceCheck.entity_type == et,
                    ComplianceCheck.entity_id == eid, ComplianceCheck.result == "PASS",
                    ComplianceCheck.checked_at >= utcnow() - timedelta(hours=24)).first()
                if audit is not None or recent is None:
                    _record(rule, et, eid, ref, True, details, None, ent_apmc, actor, audit=audit)
                continue
            summary["failed"] += 1
            exists = ComplianceCheck.query.filter_by(rule_id=rule.id, entity_type=et, entity_id=eid, result="FAIL",
                                                     closure_status="OPEN").first()
            if exists and audit is None:
                continue
            _record(rule, et, eid, ref, False, details, violation, ent_apmc, actor, audit=audit)
            summary["new_violations"] += 1
    db.session.flush()
    audit_service.log("compliance_run", "SYSTEM", entity_type="ComplianceRule", entity_id="all",
                      remarks=str(summary), user=actor, apmc_id=apmc_id)
    return summary


def manual_check(rule, actor, entity_type, entity_id, entity_ref, answers: dict, remarks=None, apmc_id=None):
    if not actor.can("compliance.manage"):
        raise PermissionDenied("Not authorised")
    if entity_type not in ENTITY_TYPES:
        raise ValidationError("Invalid entity type")
    items = rule.checklist or []
    if items:
        missing = [i for i in range(len(items)) if str(i) not in answers]
        if missing:
            raise ValidationError("Answer every checklist item")
        failed = [items[i] for i in range(len(items)) if answers.get(str(i)) != "YES"]
    else:
        failed = [] if answers.get("result") == "PASS" else ["Officer marked non-compliant"]
    details = (remarks or "") + ((" | Failed: " + "; ".join(failed)) if failed else "")
    stored = {items[i]: answers.get(str(i)) for i in range(len(items))} if items else {"result": answers.get("result")}
    chk = _record(rule, entity_type, entity_id, entity_ref, not failed, details.strip(" |") or "All items compliant",
                  "CHECKLIST_FAILURE" if failed else None, apmc_id or actor.apmc_id, actor, answers=stored)
    db.session.flush()
    audit_service.log("compliance_manual_check", "APPROVAL", chk, user=actor, remarks=details)
    return chk


def close_check(chk, actor, corrective_action, waive=False):
    if not actor.can("compliance.manage"):
        raise PermissionDenied("Not authorised")
    if chk.result != "FAIL" or chk.closure_status != "OPEN":
        raise ValidationError("Only open violations can be closed")
    if not corrective_action:
        raise ValidationError("Describe the corrective action taken")
    chk.corrective_action = corrective_action
    chk.closure_status = "WAIVED" if waive else "CLOSED"
    chk.closed_at = utcnow()
    audit_service.log("compliance_check_closed", "APPROVAL", chk, user=actor, remarks=corrective_action)
    return chk


# ------------------------------------------------------------------ show-cause notices
def _party_user(entity_type, entity_id):
    from app.models.buyer import Buyer
    from app.models.farmer import Farmer
    from app.models.transport import Driver, Transporter, Vehicle

    model = {"buyer": Buyer, "farmer": Farmer, "transporter": Transporter, "driver": Driver}.get(entity_type)
    if entity_type == "vehicle":
        v = db.session.get(Vehicle, entity_id)
        return v.transporter.user if v else None, v.transporter if v else None
    if model is None:
        return None, None
    obj = db.session.get(model, entity_id)
    return (obj.user if obj else None), obj


def issue_notice(actor, entity_type, entity_id, entity_ref, reason, due_date, check=None):
    if not actor.can("compliance.manage"):
        raise PermissionDenied("Not authorised")
    if not reason or len(reason) < 10:
        raise ValidationError("State the reason for the notice (min 10 characters)")
    if due_date is None or due_date < date.today():
        raise ValidationError("Response due date must be today or later")
    user, _obj = _party_user(entity_type, entity_id)
    n = ShowCauseNotice(notice_no=next_id("notice", utcnow().strftime("%Y")), check_id=check.id if check else None,
                        entity_type=entity_type, entity_id=entity_id, entity_ref=entity_ref,
                        issued_to_user_id=user.id if user else None, issued_by_id=actor.id, reason=reason,
                        due_date=due_date, status="ISSUED")
    db.session.add(n)
    db.session.flush()
    audit_service.log("show_cause_issued", "APPROVAL", n, user=actor, remarks=reason)
    if user:
        notification_service.notify(user, "compliance.notice", {"notice_no": n.notice_no, "reason": reason,
                                                                "due": due_date.isoformat()},
                                    link=f"/compliance/notices/{n.id}", channels=["IN_APP", "SMS", "EMAIL"])
    return n


def respond_notice(n, user, response):
    if n.issued_to_user_id != user.id:
        raise PermissionDenied("This notice is not addressed to you")
    if n.status != "ISSUED":
        raise ValidationError("Notice is no longer open for response")
    if not response or len(response) < 10:
        raise ValidationError("Response is too short")
    n.response, n.responded_at, n.status = response, utcnow(), "RESPONDED"
    audit_service.log("show_cause_responded", "RECORD", n, user=user)
    return n


def act_on_notice(n, actor, action, corrective_action=None, penalty=None, close=True):
    from app.services import party_service

    if not actor.can("compliance.manage"):
        raise PermissionDenied("Not authorised")
    if n.status in ("CLOSED",):
        raise ValidationError("Notice already closed")
    if action not in ("NONE", "WARNING", "PENALTY", "SUSPENSION", "CANCELLATION"):
        raise ValidationError("Invalid action")
    if action == "PENALTY" and not penalty:
        raise ValidationError("Penalty amount is required")
    n.action, n.corrective_action = action, corrective_action
    n.penalty_amount = penalty if action == "PENALTY" else None
    if action in ("SUSPENSION", "CANCELLATION"):
        _user, obj = _party_user(n.entity_type, n.entity_id)
        if obj is None:
            raise ValidationError("Entity cannot be suspended")
        if n.entity_type == "vehicle":
            from app.models.transport import Vehicle

            obj = db.session.get(Vehicle, n.entity_id)
        if obj.status == "APPROVED":
            target = "BLACKLISTED" if action == "CANCELLATION" and n.entity_type == "buyer" else "SUSPENDED"
            party_service.set_party_status(obj, target, actor, f"Show-cause {n.notice_no}: {n.reason[:150]}")
    n.status = "CLOSED" if close else "ACTION_TAKEN"
    if close:
        n.closed_at = utcnow()
    if n.check and n.check.closure_status == "OPEN" and corrective_action:
        n.check.corrective_action = corrective_action
        n.check.closure_status = "CLOSED"
        n.check.closed_at = utcnow()
    audit_service.log("show_cause_action", "APPROVAL", n, user=actor, remarks=f"{action} {corrective_action or ''}")
    if n.issued_to:
        notification_service.notify(n.issued_to, "compliance.notice", {
            "notice_no": n.notice_no, "reason": f"Decision: {action}. {corrective_action or ''}", "due": "-"},
            link=f"/compliance/notices/{n.id}")
    return n


# ------------------------------------------------------------------ regulatory audits
def plan_audit(actor, title, scope, period_from, period_to, apmc_id=None):
    if not actor.can("compliance.manage"):
        raise PermissionDenied("Not authorised")
    if not title:
        raise ValidationError("Title is required")
    if period_from and period_to and period_to < period_from:
        raise ValidationError("Period end must be after start")
    a = RegulatoryAudit(audit_no=next_id("compliance", "AUD"), apmc_id=apmc_id or actor.apmc_id, title=title,
                        scope=scope, period_from=period_from, period_to=period_to, auditor_id=actor.id)
    db.session.add(a)
    db.session.flush()
    audit_service.log("regulatory_audit_planned", "RECORD", a, user=actor)
    return a


def execute_audit(a, actor):
    if a.status == "COMPLETED":
        raise ValidationError("Audit already completed")
    a.status = "IN_PROGRESS"
    summary = run_automated_checks(a.apmc_id, actor, audit=a)
    audit_service.log("regulatory_audit_executed", "RECORD", a, user=actor, remarks=str(summary))
    return summary


def complete_audit(a, actor, findings):
    if not findings:
        raise ValidationError("Findings are required")
    a.findings, a.status, a.completed_at = findings, "COMPLETED", utcnow()
    audit_service.log("regulatory_audit_completed", "APPROVAL", a, user=actor)
    return a


def dashboard(apmc_id=None):
    from sqlalchemy import func

    q = db.session.query(ComplianceRule.id, ComplianceRule.code, ComplianceRule.name, ComplianceCheck.result,
                         func.count(ComplianceCheck.id)).join(ComplianceCheck, ComplianceCheck.rule_id == ComplianceRule.id)
    if apmc_id:
        q = q.filter((ComplianceCheck.apmc_id == apmc_id) | (ComplianceCheck.apmc_id.is_(None)))
    rows = q.group_by(ComplianceRule.id, ComplianceRule.code, ComplianceRule.name, ComplianceCheck.result).all()
    by_rule = {}
    for rid, code, name, result, cnt in rows:
        d = by_rule.setdefault(rid, {"code": code, "name": name, "PASS": 0, "FAIL": 0})
        d[result] = cnt
    open_q = ComplianceCheck.query.filter_by(result="FAIL", closure_status="OPEN")
    if apmc_id:
        open_q = open_q.filter((ComplianceCheck.apmc_id == apmc_id) | (ComplianceCheck.apmc_id.is_(None)))
    open_v = open_q.order_by(ComplianceCheck.id.desc()).all()
    overdue = [c for c in open_v if c.due_date and c.due_date < date.today()]
    total = sum(d["PASS"] + d["FAIL"] for d in by_rule.values())
    passed = sum(d["PASS"] for d in by_rule.values())
    return {"by_rule": list(by_rule.values()), "open": open_v, "overdue": overdue,
            "compliance_pct": round(100 * passed / total, 1) if total else None, "total": total}

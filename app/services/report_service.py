"""Module 22 - Reports: generation, frozen snapshots, checksums, signatures, status workflow, exports."""
from datetime import date

from flask import current_app

from app.extensions import db
from app.models.admin import ReportRecord
from app.models.apmc import Apmc
from app.reports.definitions import EXPORT_FORMATS, REPORTS, STATUS_CODES, ReportContext, v
from app.services import audit_service, ledger_service, notification_service
from app.services.errors import NotFound, PermissionDenied, ValidationError
from app.utils.crypto import canonical_json, sha256_hex, sign, verify_signature
from app.utils.helpers import utcnow
from app.utils.ids import next_id

# status workflow (document section 22)
FLOW = {
    "DRAFT": ["UNDER_REVIEW", "CANCELLED"],
    "UNDER_REVIEW": ["VERIFIED", "REJECTED", "DRAFT"],
    "VERIFIED": ["APPROVED", "REJECTED"],
    "APPROVED": ["FINAL"],
    "REJECTED": ["DRAFT", "CANCELLED"],
    "FINAL": ["ARCHIVED"],
    "CANCELLED": [],
    "ARCHIVED": [],
}
APPROVER_STATES = {"APPROVED", "FINAL", "REJECTED"}
assert set(FLOW) == set(STATUS_CODES)


def definition(code):
    d = REPORTS.get((code or "").upper())
    if d is None:
        raise ValidationError(f"Unknown report code {code}")
    return d


def _header(defn, apmc, date_from, date_to, user, report_no):
    yard = apmc.yards.first() if apmc else None
    return {
        "organization": apmc.name if apmc else "All APMCs",
        "title": defn.title,
        "code": defn.code,
        "report_no": report_no,
        "apmc_code": apmc.code if apmc else "ALL",
        "market_yard": yard.name if yard else "-",
        "period": (date_from.isoformat() if date_from == date_to else f"{date_from.isoformat()} to {date_to.isoformat()}"),
        "period_from": date_from.isoformat(),
        "period_to": date_to.isoformat(),
        "generated_at": utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        "generated_by": f"{user.full_name} ({user.designation or user.role_label})" if user else "System scheduler",
        "purpose": defn.purpose,
    }


def build_snapshot(code, apmc, date_from, date_to, params=None):
    """Run the builder; returns {columns, rows, sections, landscape} with Sr. No. prepended."""
    defn = definition(code)
    ctx = ReportContext(apmc=apmc, date_from=date_from, date_to=date_to, params=params or {})
    out = defn.builder(ctx)
    columns = list(out.get("columns") or defn.columns)
    rows = [[v(c) for c in r] for r in out.get("rows", [])]
    if not out.get("no_serial"):
        columns = ["Sr. No."] + columns
        rows = [[i + 1] + r for i, r in enumerate(rows)]
    sections = []
    for s in out.get("sections", []):
        s = dict(s)
        if "rows" in s:
            s["rows"] = [[v(c) for c in r] for r in s["rows"]]
        sections.append(s)
    return {"columns": columns, "rows": rows, "sections": sections, "landscape": defn.landscape}


def checksum_of(snapshot):
    body = {k: snapshot[k] for k in ("header", "columns", "rows", "sections")}
    return sha256_hex(canonical_json(body))


def generate(code, apmc_id, date_from, date_to, user, params=None):
    defn = definition(code)
    if user is not None and not (user.can("report.view") or (defn.code == "FPS" and user.role == "farmer")):
        raise PermissionDenied("Not authorised to generate reports")
    date_from = date_from or date.today()
    date_to = date_to or date_from
    if date_to < date_from:
        raise ValidationError("Period end must be on or after the start date")
    if (date_to - date_from).days > 366:
        raise ValidationError("Reporting period cannot exceed one year")
    for name, label, required in defn.params:
        if required and not (params or {}).get(name):
            raise ValidationError(f"{label} is required for this report")
    if defn.code == "FPS" and not ((params or {}).get("order") or (params or {}).get("farmer")):
        raise ValidationError("Provide a sale order number or farmer ID")
    apmc = db.session.get(Apmc, apmc_id) if apmc_id else None
    if user is not None and user.role not in ("admin", "auditor", "farmer") and user.apmc_id and apmc_id \
            and int(apmc_id) != user.apmc_id:
        raise PermissionDenied("You can only generate reports for your APMC")
    params = {k: val for k, val in (params or {}).items() if val not in (None, "")}
    report_no = next_id("report", (apmc.code if apmc else "ALL") + "-" + utcnow().strftime("%y"))
    snap = build_snapshot(defn.code, apmc, date_from, date_to, params)
    snap["header"] = _header(defn, apmc, date_from, date_to, user, report_no)
    if params:
        snap["header"]["parameters"] = params
    prev = ReportRecord.query.filter_by(code=defn.code, apmc_id=apmc.id if apmc else None, period_from=date_from,
                                        period_to=date_to).all()
    prev = [p for p in prev if (p.params or {}) == params]
    version = max([p.version for p in prev], default=0) + 1
    snap["header"]["version"] = version
    checksum = checksum_of(snap)
    sig, key_id = sign(checksum, "apmc")
    rec = ReportRecord(report_no=report_no, code=defn.code, title=defn.title, apmc_id=apmc.id if apmc else None,
                       period_from=date_from, period_to=date_to, params=params, version=version, status="DRAFT",
                       row_count=len(snap["rows"]), data_checksum=checksum, snapshot=snap,
                       generated_by_id=getattr(user, "id", None), signature=f"{key_id}:{sig}")
    db.session.add(rec)
    db.session.flush()
    audit_service.log("report_generated", "RECORD", rec, user=user, remarks=f"{defn.code} v{version} {checksum[:12]}",
                      apmc_id=rec.apmc_id)
    return rec


def can_transition(rec, user, new_status):
    if new_status not in FLOW.get(rec.status, []):
        return False
    if user is None:
        return True
    if new_status in APPROVER_STATES:
        return user.can("report.approve")
    return user.can("report.view")


def transition(rec, new_status, user, remarks=None):
    if new_status not in FLOW.get(rec.status, []):
        raise ValidationError(f"Cannot move report from {rec.status} to {new_status}")
    if not can_transition(rec, user, new_status):
        raise PermissionDenied("Not authorised for this report action")
    if new_status == "REJECTED" and not remarks:
        raise ValidationError("A reason is required to reject a report")
    if new_status == "APPROVED" and user and rec.generated_by_id == user.id and user.role != "admin":
        raise ValidationError("Maker-checker: the report generator cannot approve the same report")
    if new_status in ("APPROVED", "FINAL") and checksum_of(rec.snapshot) != rec.data_checksum:
        raise ValidationError("Report snapshot integrity check failed")
    old = rec.status
    rec.status = new_status
    rec.remarks = remarks or rec.remarks
    if new_status == "VERIFIED":
        rec.verified_by_id = getattr(user, "id", None)
    if new_status == "APPROVED":
        rec.approved_by_id = getattr(user, "id", None)
        rec.approved_at = utcnow()
        ledger_service.anchor("REPORT_APPROVED", "report", rec.report_no,
                              {"report_no": rec.report_no, "checksum": rec.data_checksum, "version": rec.version})
    audit_service.log("report_status", "APPROVAL", rec, user=user, changes=[f"{old}->{new_status}"], remarks=remarks)
    if rec.generated_by and rec.generated_by_id != getattr(user, "id", None):
        notification_service.notify(rec.generated_by, "report.status", {
            "report_no": rec.report_no, "title": rec.title, "status": new_status}, link=f"/reports/{rec.id}")
    return rec


def verify(checksum):
    """Public verification: does a report with this checksum exist, is it intact and signed?"""
    rec = ReportRecord.query.filter_by(data_checksum=(checksum or "").lower()).order_by(ReportRecord.id.desc()).first()
    if rec is None:
        return None, {"exists": False}
    intact = checksum_of(rec.snapshot) == rec.data_checksum
    sig_ok = False
    if rec.signature and ":" in rec.signature:
        _kid, sig = rec.signature.rsplit(":", 1)
        sig_ok = verify_signature(rec.data_checksum, sig, "apmc")
    return rec, {"exists": True, "intact": intact, "signature_valid": sig_ok, "status": rec.status,
                 "official": rec.status in ("APPROVED", "FINAL", "ARCHIVED")}


def file_name(rec, ext):
    """<REPORT_CODE>_<APMC_CODE>_<FROM_DATE>_<TO_DATE>_<VERSION>.<FORMAT> with the document's variants."""
    import calendar

    defn = REPORTS[rec.code]
    code = defn.file_code or rec.code
    apmc = rec.apmc.code if rec.apmc else "ALL"
    p = rec.params or {}
    entity = p.get("seal") or p.get("shipment") or p.get("order") or p.get("farmer")
    if entity:
        stem = f"{code}_{str(entity).replace('-', '')}"
    elif rec.period_from == rec.period_to:
        stem = f"{code}_{apmc}_{rec.period_from.isoformat()}"
    elif (rec.period_from.day == 1 and rec.period_from.year == rec.period_to.year
          and rec.period_from.month == rec.period_to.month
          and rec.period_to.day == calendar.monthrange(rec.period_to.year, rec.period_to.month)[1]):
        stem = f"{code}_{apmc}_{rec.period_from.strftime('%Y-%m')}"
    else:
        stem = f"{code}_{apmc}_{rec.period_from.isoformat()}_{rec.period_to.isoformat()}"
    return f"{stem}_V{rec.version}.{ext}"


def verify_url(rec):
    return current_app.config["PLATFORM_BASE_URL"].rstrip("/") + f"/reports/verify/{rec.data_checksum}"


def export(rec, fmt, user=None):
    """Returns (bytes, mimetype, filename)."""
    from app.reports import exporters

    fmt = (fmt or "").lower()
    if fmt not in EXPORT_FORMATS:
        raise ValidationError("Unsupported export format")
    data, mime, ext = exporters.export(rec, fmt)
    audit_service.log("report_exported", "DATA_ACCESS", rec, user=user, remarks=fmt)
    name = file_name(rec, ext)
    if fmt == "qrpdf":
        name = name.replace(".pdf", "_QR.pdf")
    return data, mime, name


def get(report_id):
    rec = db.session.get(ReportRecord, report_id)
    if rec is None:
        raise NotFound("Report not found")
    return rec


def visible_query(user):
    q = ReportRecord.query
    if user.role == "farmer":
        return q.filter(ReportRecord.code == "FPS", ReportRecord.generated_by_id == user.id)
    if user.role not in ("admin", "auditor") and user.apmc_id:
        q = q.filter((ReportRecord.apmc_id == user.apmc_id) | (ReportRecord.apmc_id.is_(None)))
    return q

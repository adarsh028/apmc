"""Module 21 (UI) - Compliance & regulatory."""
import json

from flask import Blueprint, abort, flash, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models.governance import ComplianceCheck, ComplianceRule, RegulatoryAudit, ShowCauseNotice
from app.services import audit_service, compliance_service
from app.services.errors import ValidationError
from app.utils.helpers import paginate, parse_date, to_decimal
from app.utils.permissions import permission_required
from app.utils.web import get_or_404, run

bp = Blueprint("compliance", __name__, url_prefix="/compliance")


def _run(fn, success=None, redirect_to=None, error_redirect=None):
    """run() whose errors return to the same page (POST-only endpoints have no GET fallback)."""
    if error_redirect is None and isinstance(redirect_to, str):
        error_redirect = redirect_to
    return run(fn, success, redirect_to, error_redirect)
TABS = ["dashboard", "rules", "checks", "notices", "audits"]


def _scope_apmc():
    return current_user.apmc_id if current_user.role != "admin" else None


@bp.get("/")
@login_required
@permission_required("compliance.manage")
def index():
    tab = request.args.get("tab", "dashboard")
    if tab not in TABS:
        tab = "dashboard"
    ctx = {"tab": tab, "rules": ComplianceRule.query.order_by(ComplianceRule.code).all(),
           "entity_types": compliance_service.ENTITY_TYPES}
    apmc_id = _scope_apmc()
    if tab == "dashboard":
        ctx["dash"] = compliance_service.dashboard(apmc_id)
    elif tab == "checks":
        q = ComplianceCheck.query
        if apmc_id:
            q = q.filter((ComplianceCheck.apmc_id == apmc_id) | (ComplianceCheck.apmc_id.is_(None)))
        for f in ("result", "closure_status", "severity"):
            if request.args.get(f):
                q = q.filter(getattr(ComplianceCheck, f) == request.args[f])
        if request.args.get("rule_id"):
            q = q.filter(ComplianceCheck.rule_id == request.args.get("rule_id", type=int))
        ctx["page"] = paginate(q, search_fields=[ComplianceCheck.check_no, ComplianceCheck.entity_ref,
                                                 ComplianceCheck.violation_type, ComplianceCheck.details],
                               sort_fields={"checked": ComplianceCheck.checked_at, "due": ComplianceCheck.due_date},
                               default_sort=ComplianceCheck.id.desc())
    elif tab == "notices":
        ctx["page"] = paginate(ShowCauseNotice.query, search_fields=[ShowCauseNotice.notice_no, ShowCauseNotice.entity_ref,
                                                                     ShowCauseNotice.reason],
                               default_sort=ShowCauseNotice.id.desc())
    elif tab == "audits":
        ctx["audits"] = RegulatoryAudit.query.order_by(RegulatoryAudit.id.desc()).all()
    return render_template("compliance/index.html", **ctx)


@bp.post("/run")
@login_required
@permission_required("compliance.manage")
def run_checks():
    res, resp, _ = _run(lambda: compliance_service.run_automated_checks(_scope_apmc(), current_user),
                       redirect_to=url_for("compliance.index", tab="checks", result="FAIL", closure_status="OPEN"))
    if res is not None:
        flash(f"Ran {res['rules']} rule(s) over {res['checked']} entities: {res['passed']} passed, {res['failed']} "
              f"failed, {res['new_violations']} new violation(s).", "success" if not res["failed"] else "warning")
    return resp


@bp.post("/rules/<int:rule_id>")
@login_required
@permission_required("compliance.manage")
def update_rule(rule_id):
    rule = get_or_404(ComplianceRule, rule_id)

    def save():
        if request.form.get("toggle"):
            rule.active = not rule.active
        else:
            sev = request.form.get("severity")
            if sev not in ("LOW", "MEDIUM", "HIGH", "CRITICAL"):
                raise ValidationError("Invalid severity")
            rule.severity = sev
            rule.name = request.form.get("name") or rule.name
            rule.description = request.form.get("description") or rule.description
            raw = (request.form.get("params") or "").strip()
            try:
                rule.params = json.loads(raw) if raw else None
            except ValueError as exc:
                raise ValidationError("Parameters must be valid JSON") from exc
            items = [x.strip() for x in (request.form.get("checklist") or "").splitlines() if x.strip()]
            rule.checklist = items or None
        audit_service.log("compliance_rule_updated", "RECORD", rule, remarks=f"active={rule.active} sev={rule.severity}")
        return rule

    _, resp, _ = _run(save, "Rule updated.", url_for("compliance.index", tab="rules"))
    return resp


@bp.post("/rules/new")
@login_required
@permission_required("compliance.manage")
def new_rule():
    def save():
        code = (request.form.get("code") or "").strip().upper()
        if not code or not request.form.get("name"):
            raise ValidationError("Code and name are required")
        if ComplianceRule.query.filter_by(code=code).first():
            raise ValidationError("Rule code already exists")
        ct = request.form.get("check_type") or "MANUAL"
        if ct != "MANUAL" and ct not in compliance_service.CHECKS:
            raise ValidationError("Unknown automated check")
        items = [x.strip() for x in (request.form.get("checklist") or "").splitlines() if x.strip()]
        r = ComplianceRule(code=code, name=request.form["name"], description=request.form.get("description"),
                           entity_type=request.form.get("entity_type") or "apmc", check_type=ct,
                           severity=request.form.get("severity") or "MEDIUM", checklist=items or None)
        db.session.add(r)
        db.session.flush()
        audit_service.log("compliance_rule_created", "RECORD", r)
        return r

    _, resp, _ = _run(save, "Rule created.", url_for("compliance.index", tab="rules"))
    return resp


@bp.post("/checks/<int:check_id>/close")
@login_required
@permission_required("compliance.manage")
def close_check(check_id):
    chk = get_or_404(ComplianceCheck, check_id)
    _, resp, _ = _run(lambda: compliance_service.close_check(chk, current_user, request.form.get("corrective_action"),
                                                            waive=bool(request.form.get("waive"))),
                     "Violation closed.", request.referrer or url_for("compliance.index", tab="checks"))
    return resp


@bp.post("/manual")
@login_required
@permission_required("compliance.manage")
def manual():
    rule = get_or_404(ComplianceRule, request.form.get("rule_id", type=int))
    answers = {k[2:]: v for k, v in request.form.items() if k.startswith("q_")}
    if not rule.checklist:
        answers["result"] = request.form.get("result")
    chk, resp, _ = _run(lambda: compliance_service.manual_check(
        rule, current_user, request.form.get("entity_type") or rule.entity_type,
        request.form.get("entity_id", type=int) or 0, request.form.get("entity_ref"), answers,
        request.form.get("remarks")), redirect_to=url_for("compliance.index", tab="checks"))
    if chk is not None:
        flash(f"Check {chk.check_no}: {chk.result}", "success" if chk.result == "PASS" else "warning")
    return resp


@bp.get("/manual/<int:rule_id>")
@login_required
@permission_required("compliance.manage")
def manual_form(rule_id):
    rule = get_or_404(ComplianceRule, rule_id)
    return render_template("compliance/manual.html", rule=rule, entity_types=compliance_service.ENTITY_TYPES)


# ------------------------------------------------------------------ show-cause notices
@bp.post("/notices/new")
@login_required
@permission_required("compliance.manage")
def new_notice():
    chk = db.session.get(ComplianceCheck, request.form.get("check_id", type=int)) if request.form.get("check_id") else None
    et = chk.entity_type if chk else request.form.get("entity_type")
    eid = chk.entity_id if chk else request.form.get("entity_id", type=int)
    ref = chk.entity_ref if chk else request.form.get("entity_ref")
    n, resp, _ = _run(lambda: compliance_service.issue_notice(current_user, et, eid, ref, request.form.get("reason"),
                                                             parse_date(request.form.get("due_date")), chk),
                     lambda x: f"Show-cause notice {x.notice_no} issued.",
                     lambda x: url_for("compliance.notice", notice_id=x.id))
    return resp


@bp.get("/notices/<int:notice_id>")
@login_required
def notice(notice_id):
    n = get_or_404(ShowCauseNotice, notice_id)
    if not (current_user.can("compliance.manage") or n.issued_to_user_id == current_user.id):
        abort(403)
    return render_template("compliance/notice.html", n=n)


@bp.post("/notices/<int:notice_id>/respond")
@login_required
def respond(notice_id):
    n = get_or_404(ShowCauseNotice, notice_id)
    _, resp, _ = _run(lambda: compliance_service.respond_notice(n, current_user, request.form.get("response")),
                     "Your response has been submitted to the APMC.", url_for("compliance.notice", notice_id=n.id))
    return resp


@bp.post("/notices/<int:notice_id>/act")
@login_required
@permission_required("compliance.manage")
def act(notice_id):
    n = get_or_404(ShowCauseNotice, notice_id)
    _, resp, _ = _run(lambda: compliance_service.act_on_notice(
        n, current_user, request.form.get("action"), request.form.get("corrective_action"),
        to_decimal(request.form.get("penalty")), close=bool(request.form.get("close"))),
        "Decision recorded.", url_for("compliance.notice", notice_id=n.id))
    return resp


@bp.get("/my-notices")
@login_required
def my_notices():
    rows = ShowCauseNotice.query.filter_by(issued_to_user_id=current_user.id).order_by(ShowCauseNotice.id.desc()).all()
    return render_template("compliance/my_notices.html", rows=rows)


# ------------------------------------------------------------------ regulatory audits
@bp.post("/audits")
@login_required
@permission_required("compliance.manage")
def plan_audit():
    a, resp, _ = _run(lambda: compliance_service.plan_audit(
        current_user, request.form.get("title"), request.form.get("scope"), parse_date(request.form.get("period_from")),
        parse_date(request.form.get("period_to"))), lambda x: f"Audit {x.audit_no} planned.",
        lambda x: url_for("compliance.audit", audit_id=x.id))
    return resp


@bp.get("/audits/<int:audit_id>")
@login_required
@permission_required("compliance.manage")
def audit(audit_id):
    a = get_or_404(RegulatoryAudit, audit_id)
    checks = a.checks.order_by(ComplianceCheck.result.asc(), ComplianceCheck.id).all()
    passed = sum(1 for c in checks if c.result == "PASS")
    return render_template("compliance/audit.html", a=a, checks=checks, passed=passed)


@bp.post("/audits/<int:audit_id>/execute")
@login_required
@permission_required("compliance.manage")
def execute_audit(audit_id):
    a = get_or_404(RegulatoryAudit, audit_id)
    res, resp, _ = _run(lambda: compliance_service.execute_audit(a, current_user),
                       redirect_to=url_for("compliance.audit", audit_id=a.id))
    if res is not None:
        flash(f"Audit checks executed: {res['checked']} entities, {res['failed']} non-compliant.", "success")
    return resp


@bp.post("/audits/<int:audit_id>/complete")
@login_required
@permission_required("compliance.manage")
def complete_audit(audit_id):
    a = get_or_404(RegulatoryAudit, audit_id)
    _, resp, _ = _run(lambda: compliance_service.complete_audit(a, current_user, request.form.get("findings")),
                     "Audit completed.", url_for("compliance.audit", audit_id=a.id))
    return resp


@bp.get("/audits/<int:audit_id>/report.pdf")
@login_required
@permission_required("compliance.manage")
def audit_pdf(audit_id):
    import io

    from flask import send_file

    from app.reports.pdf import PdfMeta, build_pdf
    from app.utils.crypto import hash_obj
    from app.utils.helpers import utcnow

    a = get_or_404(RegulatoryAudit, audit_id)
    checks = a.checks.order_by(ComplianceCheck.id).all()
    rows = [[c.check_no, c.rule.code, f"{c.entity_type} {c.entity_ref or c.entity_id}", c.result, c.violation_type or "-",
             c.severity or "-", c.corrective_action or "-", c.due_date.isoformat() if c.due_date else "-",
             c.closure_status] for c in checks]
    from app.models.apmc import Apmc

    apmc = db.session.get(Apmc, a.apmc_id) if a.apmc_id else None
    meta = PdfMeta(title=f"APMC Compliance Report (CRR) - {a.title}", report_no=a.audit_no,
                   organization=apmc.name if apmc else "APMC", apmc_code=apmc.code if apmc else "-",
                   period=f"{a.period_from or '-'} to {a.period_to or '-'}",
                   generated_at=utcnow().strftime("%d-%m-%Y %H:%M UTC"), generated_by=current_user.full_name,
                   status=a.status, checksum=hash_obj(rows)[:32], landscape=True)
    blocks = [("kv", [("Audit No.", a.audit_no), ("Scope", a.scope or "-"), ("Status", a.status),
                      ("Checks", len(checks)), ("Passed", sum(1 for c in checks if c.result == "PASS")),
                      ("Failed", sum(1 for c in checks if c.result == "FAIL"))]),
              ("heading", "Compliance checks"),
              ("table", {"columns": ["Check No.", "Rule", "Entity", "Result", "Violation", "Severity", "Corrective action",
                                     "Due", "Closure"], "rows": rows}),
              ("heading", "Findings"), ("paragraph", a.findings or "Pending")]
    return send_file(io.BytesIO(build_pdf(meta, blocks)), mimetype="application/pdf",
                     download_name=f"CRR_{a.audit_no}.pdf")


@bp.get("/checks/<int:check_id>")
@login_required
@permission_required("compliance.manage")
def check(check_id):
    chk = get_or_404(ComplianceCheck, check_id)
    notices = ShowCauseNotice.query.filter_by(check_id=chk.id).all()
    return render_template("compliance/check.html", c=chk, notices=notices)


@bp.app_template_global()
def compliance_entity_url(entity_type, entity_id):
    from app.blueprints.fraud import entity_link

    ep, kw = {"farmer": ("farmers.detail", {"farmer_id": entity_id}),
              "transporter": ("transporters.detail", {"transporter_id": entity_id}),
              "order": ("orders.detail", {"order_id": entity_id}),
              "inspection": ("quality.inspection", {"inspection_id": entity_id})}.get(entity_type, (None, {}))
    if ep is None:
        ep, kw = entity_link(entity_type, entity_id, None)
    if ep is None:
        return "#"
    from flask import current_app

    if ep not in current_app.view_functions:
        return "#"
    return url_for(ep, **kw)

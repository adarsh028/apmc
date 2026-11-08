"""Module 24 (UI) - Append-only audit trail viewer, chain verification, CSV export."""
import csv
import io

from flask import Blueprint, Response, abort, render_template, request
from flask_login import current_user, login_required

from app.extensions import db
from app.models import AuditLog
from app.services import audit_service
from app.utils.helpers import paginate, parse_date
from app.utils.permissions import Role, permission_required
from app.utils.web import get_or_404

bp = Blueprint("audit", __name__, url_prefix="/audit")
CATEGORIES = ["AUTH", "RECORD", "APPROVAL", "SEAL", "PAYMENT", "API", "SECURITY", "DATA_ACCESS", "SYSTEM"]


def _filtered():
    q = AuditLog.query
    if current_user.role != Role.ADMIN and current_user.apmc_id and current_user.role != Role.AUDITOR:
        q = q.filter((AuditLog.apmc_id == current_user.apmc_id) | (AuditLog.apmc_id.is_(None)))
    a = request.args
    if a.get("category"):
        q = q.filter(AuditLog.category == a["category"])
    if a.get("result"):
        q = q.filter(AuditLog.result == a["result"])
    if a.get("action"):
        q = q.filter(AuditLog.action.ilike(f"%{a['action']}%"))
    if a.get("user"):
        q = q.filter(AuditLog.username.ilike(f"%{a['user']}%"))
    if a.get("entity_type"):
        q = q.filter(AuditLog.entity_type == a["entity_type"])
    if a.get("entity_id"):
        q = q.filter(AuditLog.entity_id == a["entity_id"])
    if a.get("ip"):
        q = q.filter(AuditLog.ip == a["ip"])
    from datetime import datetime, time

    d1, d2 = parse_date(a.get("from")), parse_date(a.get("to"))
    if d1:
        q = q.filter(AuditLog.created_at >= datetime.combine(d1, time.min))
    if d2:
        q = q.filter(AuditLog.created_at <= datetime.combine(d2, time.max))
    return q


@bp.get("/")
@login_required
@permission_required("audit.view")
def index():
    page = paginate(_filtered(), [AuditLog.action, AuditLog.username, AuditLog.entity_id, AuditLog.remarks],
                    {"time": AuditLog.created_at, "action": AuditLog.action, "user": AuditLog.username},
                    AuditLog.id.desc(), per_page=50)
    chain = None
    if request.args.get("verify") == "1":
        ok, checked, broken = audit_service.verify_chain()
        chain = {"ok": ok, "checked": checked, "broken": broken}
        audit_service.log("audit_chain_verified", "SYSTEM", entity_type="AuditLog", entity_id="chain",
                          result="SUCCESS" if ok else "FAILURE", remarks=f"{checked} rows, broken={broken}")
        db.session.commit()
    entity_types = [e for (e,) in db.session.query(AuditLog.entity_type).distinct() if e]
    total = AuditLog.query.count()
    return render_template("audit/index.html", page=page, chain=chain, categories=CATEGORIES,
                           entity_types=sorted(entity_types), total=total)


@bp.get("/<int:log_id>")
@login_required
@permission_required("audit.view")
def detail(log_id):
    row = get_or_404(AuditLog, log_id)
    prev = AuditLog.query.filter(AuditLog.id < row.id).order_by(AuditLog.id.desc()).first()
    nxt = AuditLog.query.filter(AuditLog.id > row.id).order_by(AuditLog.id.asc()).first()
    recomputed = audit_service.compute_row_hash(row)
    link_ok = (prev.row_hash if prev else audit_service.GENESIS) == row.prev_hash
    related = (AuditLog.query.filter(AuditLog.entity_type == row.entity_type, AuditLog.entity_id == row.entity_id,
                                     AuditLog.id != row.id).order_by(AuditLog.id.desc()).limit(20).all()
               if row.entity_type and row.entity_id else [])
    return render_template("audit/detail.html", row=row, prev=prev, nxt=nxt, recomputed=recomputed, link_ok=link_ok,
                           related=related)


@bp.get("/export.csv")
@login_required
@permission_required("audit.view")
def export():
    rows = _filtered().order_by(AuditLog.id.asc()).limit(50000).all()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Audit Event ID", "Time (UTC)", "User ID", "Username", "User Role", "Category", "Action",
                "Entity Type", "Entity ID", "Previous Value Hash", "New Value Hash", "IP Address", "Device",
                "APMC", "Result", "Remarks", "Prev Row Hash", "Row Hash"])
    for r in rows:
        w.writerow([r.event_id, r.created_at.isoformat(), r.user_id, r.username, r.user_role, r.category, r.action,
                    r.entity_type, r.entity_id, r.old_value_hash, r.new_value_hash, r.ip, r.user_agent, r.apmc_id,
                    r.result, r.remarks, r.prev_hash, r.row_hash])
    audit_service.log("audit_exported", "DATA_ACCESS", entity_type="AuditLog", entity_id="csv",
                      remarks=f"{len(rows)} rows; filter={dict(request.args)}"[:500])
    db.session.commit()
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=ATR_audit_trail.csv"})


@bp.before_request
def _block_non_get():
    # The audit trail is read-only through the UI (append-only at ORM + DB trigger level).
    if request.method not in ("GET", "HEAD"):
        abort(405)

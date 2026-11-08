"""Module 25 (UI) - System administration console."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.jobs.registry import JOBS, run_job
from app.models import Apmc, BackupRecord, Department, JobRun, User
from app.models.admin import SystemSetting
from app.models.identity import ApiKey
from app.services import admin_service, audit_service, auth_service, backup_service, settings_service
from app.services.errors import ValidationError
from app.utils.helpers import paginate
from app.utils.permissions import PERMISSIONS, Role, permission_required
from app.utils.web import form_data, get_or_404, run

bp = Blueprint("admin", __name__, url_prefix="/admin")
TABS = ["users", "permissions", "settings", "apikeys", "backups", "jobs", "health", "about"]


@bp.before_request
@login_required
@permission_required("admin.system")
def _guard():
    return None


@bp.get("/")
def index():
    tab = request.args.get("tab", "users")
    if tab not in TABS:
        tab = "users"
    ctx = {"tab": tab}
    if tab == "users":
        q = User.query
        if request.args.get("role"):
            q = q.filter(User.role == request.args["role"])
        if request.args.get("state") == "locked":
            q = q.filter(User.is_locked.is_(True))
        elif request.args.get("state") == "inactive":
            q = q.filter(User.is_active_flag.is_(False))
        ctx["page"] = paginate(q, [User.username, User.full_name, User.email, User.phone],
                               {"username": User.username, "role": User.role, "last": User.last_login_at,
                                "created": User.created_at}, User.id.desc())
        ctx["apmcs"] = Apmc.query.order_by(Apmc.name).all()
        ctx["departments"] = Department.query.all()
    elif tab == "permissions":
        ctx["matrix"] = admin_service.permission_matrix()
        ctx["perms"] = PERMISSIONS
    elif tab == "settings":
        settings_service.ensure_defaults()
        db.session.commit()
        groups = {}
        for s in SystemSetting.query.order_by(SystemSetting.group, SystemSetting.key):
            groups.setdefault(s.group, []).append(s)
        ctx["groups"] = groups
    elif tab == "apikeys":
        ctx["keys"] = ApiKey.query.order_by(ApiKey.id.desc()).all()
        ctx["scopes"] = admin_service.API_SCOPES
        ctx["users"] = User.query.filter(User.is_active_flag.is_(True)).order_by(User.username).all()
    elif tab == "backups":
        rows = BackupRecord.query.order_by(BackupRecord.id.desc()).limit(50).all()
        ctx["backups"] = rows
        ctx["verified"] = {b.id: backup_service.verify_backup(b) for b in rows}
        ctx["dialect"] = db.engine.dialect.name
    elif tab == "jobs":
        last = {}
        for r in JobRun.query.order_by(JobRun.id.desc()).limit(300):
            last.setdefault(r.job_name, r)
        ctx["jobs"] = JOBS
        ctx["last"] = last
        ctx["runs"] = JobRun.query.order_by(JobRun.id.desc()).limit(30).all()
        from app.jobs.scheduler import scheduler_state

        ctx["next_runs"] = scheduler_state()
    elif tab == "health":
        ctx["sys"] = admin_service.system_health()
        ctx["integ"] = admin_service.integration_health()
    elif tab == "about":
        ctx["version"] = admin_service.version_info()
        ctx["migration"] = admin_service.migration_status()
        ctx["counts"] = {t: db.session.execute(db.text(f"SELECT COUNT(*) FROM {t}")).scalar()
                         for t in ("users", "farmers", "buyers", "produce_lots", "seals", "auctions", "sale_orders",
                                   "payments", "shipments", "ledger_entries", "audit_logs", "documents")}
    return render_template("admin/index.html", **ctx)


# ---------------------------------------------------------------- users
@bp.post("/users")
def create_user():
    data = form_data()
    res, resp, err = run(lambda: admin_service.create_staff_user(current_user, data))
    if err is not None:
        return resp
    u, temp = res
    flash(f"User {u.username} created. Temporary password: {temp} — share securely; change required at first login.",
          "success")
    return redirect(url_for("admin.index", tab="users"))


@bp.post("/users/<int:user_id>")
def update_user(user_id):
    u = get_or_404(User, user_id)
    action = request.form.get("action")
    if action == "activate":
        fn, msg = (lambda: auth_service.set_active(u, True, current_user)), "User activated."
    elif action == "deactivate":
        if u.id == current_user.id:
            flash("You cannot deactivate yourself.", "danger")
            return redirect(url_for("admin.index", tab="users"))
        fn, msg = (lambda: auth_service.set_active(u, False, current_user, request.form.get("reason"))), \
            "User deactivated and signed out."
    elif action == "unlock":
        fn, msg = (lambda: auth_service.unlock(u, current_user)), "Account unlocked."
    elif action == "reset":
        temp, resp, err = run(lambda: admin_service.admin_reset_password(current_user, u))
        if err is not None:
            return resp
        flash(f"Password reset for {u.username}. Temporary password: {temp}", "success")
        return redirect(url_for("admin.index", tab="users"))
    elif action == "disable_mfa":
        def fn():
            u.mfa_enabled, u.totp_secret_enc = False, None
            audit_service.log("mfa_reset_by_admin", "SECURITY", u)
        msg = "MFA reset."
    else:
        data = form_data()
        fn, msg = (lambda: admin_service.update_user(current_user, u, data)), "User updated."
    _, resp, _ = run(fn, msg, request.referrer or url_for("admin.index", tab="users"))
    return resp


# ---------------------------------------------------------------- permissions
@bp.post("/permissions")
def save_permissions():
    if request.form.get("reset"):
        _, resp, _ = run(lambda: admin_service.reset_permissions(current_user), "Permissions reset to defaults.",
                         url_for("admin.index", tab="permissions"))
        return resp
    granted = set()
    for key in request.form.keys():
        if key.startswith("p__"):
            _, role, perm = key.split("__", 2)
            if role in Role.ALL and perm in PERMISSIONS:
                granted.add((role, perm))
    _, resp, _ = run(lambda: admin_service.save_permission_matrix(current_user, granted),
                     lambda d: f"Permission matrix saved ({len(d)} change(s)).", url_for("admin.index", tab="permissions"))
    return resp


# ---------------------------------------------------------------- settings
@bp.post("/settings")
def save_settings():
    def save():
        changed = []
        for s in SystemSetting.query.all():
            if s.value_type == "bool":
                new = "true" if request.form.get(s.key) == "1" else "false"
                old = "true" if str(s.value).lower() in ("1", "true", "yes", "on") else "false"
            else:
                if s.key not in request.form:
                    continue
                new, old = request.form.get(s.key, "").strip(), str(s.value)
                if s.value_type == "int":
                    try:
                        int(new)
                    except ValueError as exc:
                        raise ValidationError(f"{s.key} must be an integer") from exc
                if s.value_type == "float":
                    try:
                        float(new)
                    except ValueError as exc:
                        raise ValidationError(f"{s.key} must be a number") from exc
            if new != old:
                settings_service.set_value(s.key, new, current_user.id)
                changed.append(s.key)
        audit_service.log("system_settings_updated", "SYSTEM", entity_type="SystemSetting", entity_id="settings",
                          changes=changed)
        return changed

    _, resp, _ = run(save, lambda c: f"{len(c)} setting(s) updated.", url_for("admin.index", tab="settings"))
    return resp


# ---------------------------------------------------------------- API keys
@bp.post("/apikeys")
def create_key():
    data = form_data(ints=("user_id", "expires_days"))
    res, resp, err = run(lambda: admin_service.create_api_key(current_user, data.get("name"), data.get("user_id"),
                                                              request.form.getlist("scopes"), data.get("expires_days")))
    if err is not None:
        return resp
    k, raw = res
    flash(f"API key created. Copy it now — it will not be shown again: {raw}", "success")
    return redirect(url_for("admin.index", tab="apikeys"))


@bp.post("/apikeys/<int:key_id>/revoke")
def revoke_key(key_id):
    k = get_or_404(ApiKey, key_id)
    _, resp, _ = run(lambda: admin_service.revoke_api_key(current_user, k), "API key revoked.",
                     url_for("admin.index", tab="apikeys"))
    return resp


# ---------------------------------------------------------------- backups
@bp.post("/backups")
def create_backup():
    try:
        rec = backup_service.create_backup(current_user, note=request.form.get("note") or "Manual backup")
        flash(f"Backup {rec.filename} created ({rec.size_bytes:,} bytes).", "success")
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        flash(f"Backup failed: {exc}", "danger")
    return redirect(url_for("admin.index", tab="backups"))


@bp.post("/backups/<int:backup_id>/restore")
def restore_backup(backup_id):
    rec = get_or_404(BackupRecord, backup_id)
    if request.form.get("confirm") != rec.filename:
        flash("Type the backup filename exactly to confirm the restore.", "danger")
        return redirect(url_for("admin.index", tab="backups"))
    try:
        backup_service.restore_backup(rec, current_user)
        flash(f"Database restored from {rec.filename}. A safety backup was taken first. Please sign in again.",
              "success")
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        flash(f"Restore failed: {getattr(exc, 'message', exc)}", "danger")
    return redirect(url_for("admin.index", tab="backups"))


# ---------------------------------------------------------------- jobs
@bp.post("/jobs/<name>")
def run_now(name):
    if name not in JOBS:
        flash("Unknown job", "danger")
        return redirect(url_for("admin.index", tab="jobs"))
    audit_service.log("job_run_manual", "SYSTEM", entity_type="Job", entity_id=name)
    db.session.commit()
    r = run_job(name, trigger="MANUAL")
    flash(f"{name}: {r.status} — {(r.output or '')[:200]}", "success" if r.status == "SUCCESS" else "danger")
    return redirect(url_for("admin.index", tab="jobs"))

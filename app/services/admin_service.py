"""Module 25 - System administration: users, permission matrix, API keys, health & integrations."""
import hashlib
import secrets
import time
from datetime import timedelta

from flask import current_app
from sqlalchemy import func, text

from app.extensions import db
from app.models.admin import IntegrationLog, JobRun
from app.models.identity import ApiKey, RolePermission, User
from app.services import audit_service, auth_service
from app.services.errors import NotFound, PermissionDenied, ValidationError
from app.utils.helpers import utcnow
from app.utils.permissions import DEFAULT_ROLE_PERMISSIONS, PERMISSIONS, Role

API_SCOPES = ["read", "write", "devices", "payments", "reports"]


def _admin(user):
    if not user.can("admin.system"):
        raise PermissionDenied("Administrator access required")


# ---------------------------------------------------------------- users
def create_staff_user(admin, data):
    _admin(admin)
    role = data.get("role")
    if role not in Role.ALL:
        raise ValidationError("Invalid role")
    apmc_id = int(data["apmc_id"]) if data.get("apmc_id") else None
    if (role in Role.STAFF or role in Role.YARD) and role != Role.ADMIN and not apmc_id:
        raise ValidationError("APMC staff must be assigned to an APMC")
    temp = data.get("password") or ("Tmp@" + secrets.token_hex(4) + "A1")
    u = auth_service.register({**data, "password": temp}, role=role, created_by=admin, apmc_id=apmc_id)
    if data.get("department_id"):
        u.department_id = int(data["department_id"])
    return u, temp


def update_user(admin, target, data):
    _admin(admin)
    changes = []
    if data.get("role") and data["role"] != target.role:
        if data["role"] not in Role.ALL:
            raise ValidationError("Invalid role")
        if target.id == admin.id:
            raise ValidationError("You cannot change your own role")
        changes.append(f"role:{target.role}->{data['role']}")
        target.role = data["role"]
        target._perm_cache = None
    if "apmc_id" in data:
        new = int(data["apmc_id"]) if data.get("apmc_id") else None
        if new != target.apmc_id:
            changes.append("apmc_id")
            target.apmc_id = new
    for f in ("designation", "full_name"):
        if data.get(f) and data[f] != getattr(target, f):
            setattr(target, f, data[f])
            changes.append(f)
    if "department_id" in data:
        target.department_id = int(data["department_id"]) if data.get("department_id") else None
    audit_service.log("user_updated", "SECURITY", target, changes=changes, user=admin)
    return target


def admin_reset_password(admin, target):
    _admin(admin)
    temp = "Tmp@" + secrets.token_hex(4) + "A1"
    target.password_hash = auth_service.hash_password(temp)
    target.must_change_password = True
    target.is_locked, target.failed_logins, target.locked_until = False, 0, None
    for s in target.sessions:
        if s.revoked_at is None:
            s.revoked_at = utcnow()
    audit_service.log("password_admin_reset", "SECURITY", target, user=admin)
    return temp


# ---------------------------------------------------------------- permission matrix
def permission_matrix():
    rows = RolePermission.query.all()
    if not rows:
        return {r: set(p) for r, p in DEFAULT_ROLE_PERMISSIONS.items()}
    m = {r: set() for r in Role.ALL}
    for row in rows:
        m.setdefault(row.role, set()).add(row.permission)
    return m


def save_permission_matrix(admin, granted: set):
    """granted: set of (role, permission). Admin keeps all permissions."""
    _admin(admin)
    before = permission_matrix()
    RolePermission.query.delete()
    for role in Role.ALL:
        for perm in PERMISSIONS:
            if role == Role.ADMIN or (role, perm) in granted:
                db.session.add(RolePermission(role=role, permission=perm))
    after = {r: {p for (rr, p) in granted if rr == r} for r in Role.ALL}
    diff = []
    for r in Role.ALL:
        if r == Role.ADMIN:
            continue
        add = after[r] - before.get(r, set())
        rem = before.get(r, set()) - after[r]
        diff += [f"+{r}:{p}" for p in sorted(add)] + [f"-{r}:{p}" for p in sorted(rem)]
    audit_service.log("permissions_updated", "SECURITY", entity_type="RolePermission", entity_id="matrix",
                      changes=diff[:200], user=admin)
    return diff


def reset_permissions(admin):
    _admin(admin)
    granted = {(r, p) for r, ps in DEFAULT_ROLE_PERMISSIONS.items() for p in ps}
    return save_permission_matrix(admin, granted)


# ---------------------------------------------------------------- API keys
def _hash_secret(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


def create_api_key(admin, name, owner_id, scopes, expires_days=None):
    _admin(admin)
    if not name:
        raise ValidationError("Name is required")
    owner = db.session.get(User, int(owner_id)) if owner_id else admin
    if owner is None:
        raise ValidationError("Owner user not found")
    bad = [s for s in scopes if s not in API_SCOPES]
    if bad or not scopes:
        raise ValidationError("Select valid scopes")
    prefix = secrets.token_hex(4)
    while ApiKey.query.filter_by(key_prefix=prefix).first():
        prefix = secrets.token_hex(4)
    secret = secrets.token_urlsafe(32)
    k = ApiKey(name=name, key_prefix=prefix, key_hash=_hash_secret(secret), user_id=owner.id,
               scopes=",".join(scopes), active=True,
               expires_at=utcnow() + timedelta(days=int(expires_days)) if expires_days else None)
    db.session.add(k)
    db.session.flush()
    audit_service.log("api_key_created", "SECURITY", k, remarks=f"{name} scopes={k.scopes}", user=admin)
    return k, f"apmc_{prefix}_{secret}"


def revoke_api_key(admin, key):
    _admin(admin)
    key.active = False
    key.revoked_at = utcnow()
    audit_service.log("api_key_revoked", "SECURITY", key, user=admin)
    return key


def authenticate_api_key(raw):
    """Returns (ApiKey, User) or (None, None). Used by REST API / device endpoints."""
    if not raw or not raw.startswith("apmc_"):
        return None, None
    try:
        _, prefix, secret = raw.split("_", 2)
    except ValueError:
        return None, None
    k = ApiKey.query.filter_by(key_prefix=prefix, active=True).first()
    if k is None or not secrets.compare_digest(k.key_hash, _hash_secret(secret)):
        return None, None
    if k.expires_at and k.expires_at < utcnow():
        return None, None
    k.last_used_at = utcnow()
    return k, k.user


# ---------------------------------------------------------------- health
def integration_health(hours=24):
    since = utcnow() - timedelta(hours=hours)
    rows = (db.session.query(IntegrationLog.integration, IntegrationLog.provider, func.count(IntegrationLog.id),
                             func.sum(db.case((IntegrationLog.success.is_(True), 1), else_=0)),
                             func.avg(IntegrationLog.latency_ms), func.max(IntegrationLog.created_at))
            .filter(IntegrationLog.created_at >= since)
            .group_by(IntegrationLog.integration, IntegrationLog.provider).all())
    out = []
    for integ, provider, calls, ok, avg, last in rows:
        rate = round(100.0 * (ok or 0) / calls, 1) if calls else None
        out.append({"integration": integ, "provider": provider, "calls": calls, "success_rate": rate,
                    "avg_latency_ms": round(avg or 0, 1), "last_call": last,
                    "status": "OK" if rate is None or rate >= 95 else "DEGRADED" if rate >= 70 else "DOWN"})
    configured = {k: current_app.config.get(v) for k, v in {
        "payment": "PAYMENT_PROVIDER", "sms": "SMS_PROVIDER", "email": "EMAIL_PROVIDER", "push": "PUSH_PROVIDER",
        "kyc": "KYC_PROVIDER", "blockchain": "BLOCKCHAIN_PROVIDER", "anomaly": "ANOMALY_PROVIDER"}.items()}
    errors = IntegrationLog.query.filter(IntegrationLog.success.is_(False)).order_by(IntegrationLog.id.desc()).limit(15).all()
    return {"rows": out, "configured": configured, "recent_errors": errors}


def system_health():
    t0 = time.perf_counter()
    try:
        db.session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # noqa: BLE001
        db_ok = False
    db_ms = round((time.perf_counter() - t0) * 1000, 1)
    from app.jobs.scheduler import scheduler_state
    from app.services import audit_service as a
    from app.services import ledger_service

    ok, checked, broken = a.verify_chain()
    ledger = ledger_service.verify_chain()
    last_jobs = {}
    for r in JobRun.query.order_by(JobRun.id.desc()).limit(200):
        last_jobs.setdefault(r.job_name, r)
    return {"db_ok": db_ok, "db_ms": db_ms, "db_dialect": db.engine.dialect.name,
            "scheduler_enabled": current_app.config.get("SCHEDULER_ENABLED"), "scheduler": scheduler_state(),
            "audit_ok": ok, "audit_rows": checked, "audit_broken_at": broken, "ledger": ledger,
            "last_jobs": last_jobs}


def migration_status():
    try:
        row = db.session.execute(text("SELECT version_num FROM alembic_version")).first()
        current = row[0] if row else None
    except Exception:  # noqa: BLE001
        db.session.rollback()
        current = None
    head = None
    try:
        import os

        from alembic.config import Config
        from alembic.script import ScriptDirectory

        mig = os.path.join(os.path.dirname(current_app.root_path), "migrations")
        if os.path.exists(os.path.join(mig, "env.py")):
            cfg = Config()
            cfg.set_main_option("script_location", mig)
            head = ScriptDirectory.from_config(cfg).get_current_head()
    except Exception:  # noqa: BLE001
        head = None
    mode = "alembic" if current else "create_all (no alembic revision stamped)"
    return {"current": current, "head": head, "mode": mode, "up_to_date": current == head if head else None}


def version_info():
    import platform
    import sys
    from importlib.metadata import version

    return {"app": current_app.config["APP_VERSION"], "python": sys.version.split()[0], "flask": version("flask"),
            "sqlalchemy": version("sqlalchemy"), "platform": platform.platform()}


def get_user_or_404(uid):
    u = db.session.get(User, uid)
    if u is None:
        raise NotFound("User not found")
    return u

"""Module 24 - Append-only, hash-chained audit trail."""
import uuid

from flask import has_request_context, request
from sqlalchemy import event, text

from app.extensions import db
from app.models.admin import AuditLog
from app.utils.crypto import hash_obj, sha256_hex
from app.utils.helpers import utcnow

GENESIS = "0" * 64


class AuditImmutableError(Exception):
    pass


def _current_actor():
    try:
        from flask_login import current_user

        if has_request_context() and current_user and current_user.is_authenticated:
            return current_user
    except Exception:  # noqa: BLE001
        return None
    return None


def value_hash(obj) -> str | None:
    if obj is None:
        return None
    if hasattr(obj, "to_dict"):
        obj = obj.to_dict()
    return hash_obj(obj)


def log(action, category="RECORD", entity=None, entity_type=None, entity_id=None, old=None, new=None,
        changes=None, result="SUCCESS", remarks=None, user=None, apmc_id=None):
    """Append one audit row. `old`/`new` may be dicts or models; only their hashes are stored."""
    actor = user or _current_actor()
    if entity is not None:
        entity_type = entity_type or entity.__class__.__name__
        entity_id = entity_id or getattr(entity, "id", None)
        if apmc_id is None:
            apmc_id = getattr(entity, "apmc_id", None)
    if apmc_id is None and actor is not None:
        apmc_id = getattr(actor, "apmc_id", None)

    ip = ua = None
    if has_request_context():
        ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip() or None
        ua = (request.user_agent.string or "")[:255]

    prev = db.session.query(AuditLog.row_hash).order_by(AuditLog.id.desc()).limit(1).scalar() or GENESIS
    row = AuditLog(
        event_id=str(uuid.uuid4()),
        category=category,
        action=action,
        user_id=getattr(actor, "id", None),
        username=getattr(actor, "username", None),
        user_role=getattr(actor, "role", None),
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        old_value_hash=value_hash(old),
        new_value_hash=value_hash(new),
        changes=changes,
        ip=ip,
        user_agent=ua,
        apmc_id=apmc_id,
        result=result,
        remarks=(remarks or "")[:500] or None,
        prev_hash=prev,
        created_at=utcnow(),
    )
    row.row_hash = compute_row_hash(row)
    db.session.add(row)
    db.session.flush()
    return row


def compute_row_hash(row: AuditLog) -> str:
    return sha256_hex("|".join(str(x) for x in (
        row.prev_hash, row.event_id, row.category, row.action, row.user_id, row.user_role, row.entity_type,
        row.entity_id, row.old_value_hash, row.new_value_hash, row.result, row.remarks,
        row.created_at.isoformat() if row.created_at else "",
    )))


def verify_chain(limit=None):
    """Recompute the audit chain. Returns (ok, checked, first_broken_id)."""
    prev = GENESIS
    checked = 0
    q = AuditLog.query.order_by(AuditLog.id.asc())
    if limit:
        q = q.limit(limit)
    for row in q.yield_per(500):
        checked += 1
        if row.prev_hash != prev or compute_row_hash(row) != row.row_hash:
            return False, checked, row.id
        prev = row.row_hash
    return True, checked, None


def model_changes(model) -> list:
    """Names of columns modified on a SQLAlchemy instance (values are not logged)."""
    from sqlalchemy import inspect

    state = inspect(model)
    return [attr.key for attr in state.attrs if attr.history.has_changes()]


# ---------------------------------------------------------------- immutability guards
@event.listens_for(AuditLog, "before_update")
def _block_update(mapper, connection, target):
    raise AuditImmutableError("Audit log is append-only; updates are not permitted.")


@event.listens_for(AuditLog, "before_delete")
def _block_delete(mapper, connection, target):
    raise AuditImmutableError("Audit log is append-only; deletes are not permitted.")


TRIGGERS_SQLITE = [
    """CREATE TRIGGER IF NOT EXISTS audit_logs_no_update BEFORE UPDATE ON audit_logs
       BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;""",
    """CREATE TRIGGER IF NOT EXISTS audit_logs_no_delete BEFORE DELETE ON audit_logs
       BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;""",
]
TRIGGERS_POSTGRES = [
    """CREATE OR REPLACE FUNCTION audit_logs_immutable() RETURNS trigger AS $$
       BEGIN RAISE EXCEPTION 'audit_logs is append-only'; END; $$ LANGUAGE plpgsql;""",
    "DROP TRIGGER IF EXISTS audit_logs_no_modify ON audit_logs;",
    """CREATE TRIGGER audit_logs_no_modify BEFORE UPDATE OR DELETE ON audit_logs
       FOR EACH ROW EXECUTE FUNCTION audit_logs_immutable();""",
]


def install_db_triggers():
    dialect = db.engine.dialect.name
    stmts = TRIGGERS_SQLITE if dialect == "sqlite" else TRIGGERS_POSTGRES if dialect == "postgresql" else []
    with db.engine.begin() as conn:
        for s in stmts:
            conn.execute(text(s))

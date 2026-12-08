"""Replay protection. `once()` runs `create()` at most once per (scope, key); a replay returns the original result."""
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.yard_ledger import IdempotencyKey
from app.services.errors import ServiceError
from app.utils.crypto import hash_obj
from app.utils.helpers import utcnow


class IdempotencyConflict(ServiceError):
    status_code = 409


def once(scope, key, payload, create, load, user=None, ref_of=lambda r: str(r.id)):
    """Return (result, replayed).

    The key row is inserted in the SAME transaction as the operation: if the operation fails and rolls back, the key
    disappears with it and the client may retry. Two concurrent requests with one key are serialised by the UNIQUE
    (scope, key) constraint - the loser reads the winner's result.
    """
    if not key:
        return create(), False
    row = IdempotencyKey(scope=scope, key=str(key)[:120], user_id=getattr(user, "id", None),
                         request_hash=hash_obj(payload), created_at=utcnow())
    try:
        with db.session.begin_nested():
            db.session.add(row)
            db.session.flush()
    except IntegrityError:
        existing = IdempotencyKey.query.filter_by(scope=scope, key=str(key)[:120]).first()
        if existing is None:  # pragma: no cover - key vanished between the failure and the read
            raise IdempotencyConflict("Duplicate request could not be resolved, please retry") from None
        if existing.request_hash != hash_obj(payload):
            raise IdempotencyConflict("This idempotency key was already used with different request data",
                                      code="IDEMPOTENCY_KEY_REUSED") from None
        if not existing.result_ref:
            raise IdempotencyConflict("The original request is still being processed", code="IN_PROGRESS") from None
        return load(existing.result_ref), True
    result = create()
    row.result_ref = ref_of(result)
    return result, False

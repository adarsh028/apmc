"""API key management. Key format: apmc_<prefix>_<secret>; only sha256(full key) is stored."""
import hashlib
import hmac
import secrets

from app.extensions import db
from app.models.identity import ApiKey
from app.services import audit_service
from app.services.errors import ValidationError
from app.utils.helpers import utcnow

SCOPES = ["read", "write", "device"]


def _hash(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode()).hexdigest()


def _split(plaintext: str):
    parts = (plaintext or "").strip().split("_", 2)
    if len(parts) != 3 or parts[0] != "apmc" or not parts[1] or not parts[2]:
        return None, None
    return parts[1], parts[2]


def parse(plaintext: str):
    return _split(plaintext)[0]


def generate(user, name, scopes, expires_at=None, actor=None):
    if not name:
        raise ValidationError("Key name is required")
    if isinstance(scopes, str):
        scopes = [s.strip() for s in scopes.replace(",", " ").split() if s.strip()]
    scopes = [s for s in scopes or ["read"] if s in SCOPES] or ["read"]
    prefix = secrets.token_hex(4)
    while ApiKey.query.filter_by(key_prefix=prefix).first():
        prefix = secrets.token_hex(4)
    plaintext = f"apmc_{prefix}_{secrets.token_urlsafe(32).replace('_', '-')}"
    key = ApiKey(name=name, key_prefix=prefix, key_hash=_hash(plaintext), user_id=user.id, scopes=" ".join(scopes),
                 expires_at=expires_at, active=True)
    db.session.add(key)
    db.session.flush()
    audit_service.log("api_key_created", "SECURITY", key, user=actor or user, remarks=f"{name} [{' '.join(scopes)}]")
    return key, plaintext


def verify(plaintext):
    prefix, secret = _split(plaintext)
    if prefix is None:
        return None
    key = ApiKey.query.filter_by(key_prefix=prefix).first()
    # keys minted here store sha256(full key); keys minted by admin_service store sha256(secret part)
    if key is None or not (hmac.compare_digest(key.key_hash, _hash(plaintext.strip()))
                           or hmac.compare_digest(key.key_hash, _hash(secret))):
        return None
    if not key.active or key.revoked_at is not None:
        return None
    if key.expires_at and key.expires_at < utcnow():
        return None
    if not key.user or not key.user.is_active:
        return None
    return key


ALIASES = {"devices": "device"}  # admin_service uses the plural form


def scopes_of(key):
    out = []
    for x in (key.scopes or "").replace(",", " ").split():
        x = ALIASES.get(x, x)
        if x and x not in out:
            out.append(x)
    return out


def has_scope(key, scope):
    return scope in scopes_of(key)


def revoke(key, actor=None):
    key.active = False
    key.revoked_at = utcnow()
    audit_service.log("api_key_revoked", "SECURITY", key, user=actor, remarks=key.name)
    return key

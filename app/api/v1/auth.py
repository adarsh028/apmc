"""API authentication: Bearer API key (scoped) or the browser session; every call is audited."""
from functools import wraps

from flask import g, jsonify, request
from flask_login import current_user

from app.extensions import db
from app.services import apikey_service, audit_service
from app.utils.helpers import utcnow


def _api_error(status, code, message):
    return jsonify({"error": code, "message": message}), status


def resolve_principal():
    """Sets g.api_user / g.api_key. Returns error response or None."""
    g.api_key = None
    g.api_user = None
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        key = apikey_service.verify(auth[7:])
        if key is None:
            audit_service.log("api_auth_failed", "SECURITY", entity_type="ApiKey",
                              entity_id=(apikey_service.parse(auth[7:]) or "?")[:60], result="DENIED")
            db.session.commit()
            return _api_error(401, "unauthorized", "Invalid, expired or revoked API key")
        g.api_key, g.api_user = key, key.user
        key.last_used_at = utcnow()
        return None
    if current_user.is_authenticated:
        g.api_user = current_user._get_current_object()
        return None
    return _api_error(401, "unauthorized", "Authentication required (Bearer API key or session)")


def api_auth(scope="read", roles=None, perm=None):
    """Decorator: authenticate, enforce key scope / user role / permission, audit the call."""

    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            err = resolve_principal()
            if err:
                return err
            user = g.api_user
            if g.api_key is not None and not apikey_service.has_scope(g.api_key, scope):
                if not (scope == "read" and (apikey_service.has_scope(g.api_key, "write")
                                             or apikey_service.has_scope(g.api_key, "device"))):
                    return _api_error(403, "forbidden", f"API key lacks the '{scope}' scope")
            if roles and user.role not in roles and user.role != "admin":
                return _api_error(403, "forbidden", "Role not permitted for this endpoint")
            if perm and not user.can(perm):
                return _api_error(403, "forbidden", "Permission denied")
            resp = fn(*a, **kw)
            status = resp[1] if isinstance(resp, tuple) else getattr(resp, "status_code", 200)
            try:
                audit_service.log(f"api {request.method} {request.url_rule.rule if request.url_rule else request.path}",
                                  "API", entity_type="api", entity_id=request.path[:60], user=user,
                                  result="SUCCESS" if status < 400 else "FAILURE",
                                  remarks=f"key={g.api_key.key_prefix if g.api_key else 'session'} status={status}")
                db.session.commit()
            except Exception:  # noqa: BLE001
                db.session.rollback()
            return resp

        return wrapper

    return deco


def rate_key():
    """Rate-limit bucket: per API key, else per remote address."""
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return "key:" + (apikey_service.parse(auth[7:]) or "bad")
    return "ip:" + (request.remote_addr or "")

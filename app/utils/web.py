"""Helpers shared by blueprints: form parsing, service-call wrapper, ownership checks."""
from functools import wraps

from flask import abort, flash, jsonify, redirect, request
from flask_login import current_user

from app.extensions import db
from app.services.errors import ServiceError
from app.utils.helpers import parse_date, parse_datetime, to_decimal, to_float, to_int


def form_data(dates=(), datetimes=(), ints=(), floats=(), decimals=(), bools=()):
    """request.form -> dict with typed values (empty strings become None)."""
    data = {}
    for k in request.form.keys():
        vals = request.form.getlist(k)
        v = vals if len(vals) > 1 else (vals[0].strip() if isinstance(vals[0], str) else vals[0])
        if v == "":
            v = None
        data[k] = v
    for k in dates:
        data[k] = parse_date(data.get(k))
    for k in datetimes:
        data[k] = parse_datetime(data.get(k))
    for k in ints:
        data[k] = to_int(data.get(k))
    for k in floats:
        data[k] = to_float(data.get(k))
    for k in decimals:
        data[k] = to_decimal(data.get(k))
    for k in bools:
        data[k] = request.form.get(k) in ("1", "on", "true", "yes")
    return data


def run(fn, success=None, redirect_to=None, error_redirect=None):
    """Execute a service call inside a transaction.

    On success: commit, flash `success`, redirect to `redirect_to` (callable receiving the result or URL).
    On ServiceError: rollback, flash the message (+details), redirect back (or to error_redirect).
    Returns (result, response) - response is None if caller should render instead.
    """
    try:
        result = fn()
        db.session.commit()
    except ServiceError as e:
        db.session.rollback()
        msg = e.message
        failed = getattr(e, "failed_guards", None)
        if failed:
            msg = msg.split(":")[0] + ". Blocked because: " + "; ".join(failed)
        flash(msg, "danger")
        target = error_redirect or request.referrer or request.path
        return None, redirect(target), e
    if success:
        flash(success if isinstance(success, str) else success(result), "success")
    if redirect_to is None:
        return result, None, None
    url = redirect_to(result) if callable(redirect_to) else redirect_to
    return result, redirect(url), None


def json_run(fn, status=200):
    try:
        result = fn()
        db.session.commit()
    except ServiceError as e:
        db.session.rollback()
        return jsonify({"error": e.code, "message": e.message, "details": e.details,
                        "failed_guards": getattr(e, "failed_guards", [])}), e.status_code
    return jsonify(result if isinstance(result, (dict, list)) else {"ok": True}), status


def own_party_or_staff(party_id, staff_perm):
    """Allow the owning party (farmer/buyer/transporter) or staff with `staff_perm`."""
    p = current_user.party
    if p is not None and p.id == party_id:
        return True
    if current_user.can(staff_perm):
        return True
    abort(403)


def get_or_404(model, ident):
    obj = db.session.get(model, ident)
    if obj is None:
        abort(404)
    return obj


def apmc_scope(query, column):
    """Restrict staff (non-admin) queries to their APMC."""
    from app.utils.permissions import Role

    if current_user.role != Role.ADMIN and current_user.apmc_id and current_user.role in Role.STAFF:
        return query.filter(column == current_user.apmc_id)
    return query


def staff_required(fn):
    from app.utils.permissions import Role

    @wraps(fn)
    def wrapper(*a, **kw):
        if current_user.role not in Role.STAFF:
            abort(403)
        return fn(*a, **kw)

    return wrapper

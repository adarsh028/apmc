"""Data scoping for the yard: a commission agent sees only their own stock, a farmer only their own produce, APMC
staff only their APMC. Applied on EVERY query and re-checked on every detail / write path (never frontend only)."""
from flask_login import current_user
from sqlalchemy import false

from app.extensions import db
from app.models.yard import CommissionAgent, InwardItem, YardLot
from app.services.errors import PermissionDenied
from app.utils.permissions import Role


def _user(user=None):
    return user or current_user


def current_agent(user=None):
    u = _user(user)
    if u.role != Role.COMMISSION_AGENT:
        return None
    return CommissionAgent.query.filter_by(user_id=u.id).first()


def _own_farmer_id(u):
    p = u.party if u.role == Role.FARMER else None
    return p.id if p else None


def _kind(u):
    if u.role == Role.ADMIN:
        return "all"
    if u.role == Role.COMMISSION_AGENT:
        return "agent"
    if u.role == Role.FARMER:
        return "farmer"
    if u.role in Role.STAFF or u.role in Role.YARD:
        return "apmc"
    return "none"


def scope_lots(query, user=None):
    u = _user(user)
    k = _kind(u)
    if k == "all":
        return query
    if k == "agent":
        a = current_agent(u)
        return query.filter(YardLot.agent_id == a.id) if a else query.filter(false())
    if k == "farmer":
        fid = _own_farmer_id(u)
        return query.filter(YardLot.farmer_id == fid) if fid else query.filter(false())
    if k == "apmc":
        return query.filter(YardLot.apmc_id == u.apmc_id) if u.apmc_id else query
    return query.filter(false())


def scope_items(query, user=None):
    """Scope a query over InwardItem (join InwardGatePass yourself if you need the APMC filter)."""
    from app.models.yard import InwardGatePass

    u = _user(user)
    k = _kind(u)
    if k == "all":
        return query
    if k == "agent":
        a = current_agent(u)
        return query.filter(InwardItem.agent_id == a.id) if a else query.filter(false())
    if k == "farmer":
        fid = _own_farmer_id(u)
        return query.filter(InwardItem.farmer_id == fid) if fid else query.filter(false())
    if k == "apmc":
        if not u.apmc_id:
            return query
        return query.filter(InwardItem.gate_pass_id.in_(
            db.session.query(InwardGatePass.id).filter(InwardGatePass.apmc_id == u.apmc_id)))
    return query.filter(false())


def scope_passes(query, user=None):
    from app.models.yard import InwardGatePass

    u = _user(user)
    k = _kind(u)
    if k == "all":
        return query
    if k in ("agent", "farmer"):
        ids = scope_items(db.session.query(InwardItem.gate_pass_id), u).subquery()
        return query.filter(InwardGatePass.id.in_(db.session.query(ids.c.gate_pass_id)))
    if k == "apmc":
        return query.filter(InwardGatePass.apmc_id == u.apmc_id) if u.apmc_id else query
    return query.filter(false())


def can_see_lot(lot, user=None) -> bool:
    u = _user(user)
    k = _kind(u)
    if k == "all":
        return True
    if k == "agent":
        a = current_agent(u)
        return bool(a and lot.agent_id == a.id)
    if k == "farmer":
        return _own_farmer_id(u) == lot.farmer_id
    if k == "apmc":
        return not u.apmc_id or lot.apmc_id == u.apmc_id
    return False


def assert_lot_access(lot, user=None):
    if not can_see_lot(lot, user):
        raise PermissionDenied("You are not authorised to access this lot")


def visible_items(gate_pass, user=None):
    """Items of a gate pass the user may see (an agent sees only their own line items, a farmer only theirs)."""
    u = _user(user)
    k = _kind(u)
    items = list(gate_pass.items)
    if k == "agent":
        a = current_agent(u)
        return [i for i in items if a and i.agent_id == a.id]
    if k == "farmer":
        fid = _own_farmer_id(u)
        return [i for i in items if i.farmer_id == fid]
    return items


def assert_pass_access(gate_pass, user=None):
    u = _user(user)
    k = _kind(u)
    if k == "none":
        raise PermissionDenied("You are not authorised to access this gate pass")
    if k == "apmc" and u.apmc_id and gate_pass.apmc_id != u.apmc_id:
        raise PermissionDenied("You are not authorised to access this gate pass")
    if k in ("agent", "farmer") and not visible_items(gate_pass, u):
        raise PermissionDenied("You are not authorised to access this gate pass")


def assert_apmc(obj_apmc_id, user=None):
    u = _user(user)
    if u.role != Role.ADMIN and u.apmc_id and obj_apmc_id != u.apmc_id:
        raise PermissionDenied("This record belongs to a different APMC")

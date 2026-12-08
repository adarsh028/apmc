"""Commission-agent registry, licences, yard locations and the agent <-> location authorisation."""
import re
import secrets
from datetime import date, timedelta

from app.extensions import db
from app.models import Apmc, MarketYard
from app.models.yard import AgentLocation, AgentStatus, CommissionAgent, YardLocation, YardLot
from app.models.yard_ledger import InventoryBalance
from app.services import audit_service, auth_service
from app.services.errors import NotFound, PermissionDenied, ValidationError
from app.utils.helpers import utcnow
from app.utils.ids import next_id
from app.utils.permissions import Role

MOBILE_RE = re.compile(r"^[6-9]\d{9}$")
LOCATION_TYPES = ["SHED", "PLATFORM", "GODOWN", "OPEN_YARD"]
STATUS_FLOW = {
    AgentStatus.PENDING: {AgentStatus.APPROVED, AgentStatus.REJECTED},
    AgentStatus.APPROVED: {AgentStatus.SUSPENDED},
    AgentStatus.SUSPENDED: {AgentStatus.APPROVED},
    AgentStatus.REJECTED: {AgentStatus.PENDING},
}


def _require(actor, perm="agent.manage"):
    if not actor.can(perm):
        raise PermissionDenied("You do not have permission to manage commission agents")


def _apmc_for(actor, apmc_id=None):
    apmc_id = apmc_id or actor.apmc_id
    if not apmc_id:
        raise ValidationError("An APMC is required", details={"apmc_id": "required"})
    if actor.role != Role.ADMIN and actor.apmc_id and actor.apmc_id != int(apmc_id):
        raise PermissionDenied("You can only manage agents of your own APMC")
    apmc = db.session.get(Apmc, int(apmc_id))
    if apmc is None:
        raise NotFound("APMC not found")
    return apmc


def _validate(data, existing=None):
    errors = {}
    if not (data.get("business_name") or "").strip():
        errors["business_name"] = "required"
    if not (data.get("contact_name") or "").strip():
        errors["contact_name"] = "required"
    mobile = re.sub(r"\D", "", data.get("mobile") or "")
    if mobile and not MOBILE_RE.match(mobile):
        errors["mobile"] = "Enter a valid 10-digit mobile number"
    if not (data.get("licence_no") or "").strip():
        errors["licence_no"] = "required"
    vf, vt = data.get("licence_valid_from"), data.get("licence_valid_to")
    if not vt:
        errors["licence_valid_to"] = "required"
    elif vf and vt < vf:
        errors["licence_valid_to"] = "must not be before the start date"
    if errors:
        raise ValidationError("Please correct the highlighted fields", details=errors)
    lic = data["licence_no"].strip()
    q = CommissionAgent.query.filter(db.func.lower(CommissionAgent.licence_no) == lic.lower())
    if existing is not None:
        q = q.filter(CommissionAgent.id != existing.id)
    if q.first():
        raise ValidationError("This licence number is already registered", details={"licence_no": "duplicate"})
    return mobile or None


def create_agent(actor, data, apmc_id=None):
    """Register a commission agent. If `username` is supplied a login (role commission_agent) is created too.
    Returns (agent, temporary_password_or_None)."""
    _require(actor)
    apmc = _apmc_for(actor, apmc_id)
    mobile = _validate(data)
    user = temp = None
    if data.get("username"):
        temp = data.get("password") or ("Tmp@" + secrets.token_hex(4) + "A1")
        user = auth_service.register(
            {"username": data["username"], "full_name": data["contact_name"].strip(), "phone": mobile,
             "email": data.get("email"), "password": temp, "designation": "Commission Agent"},
            role=Role.COMMISSION_AGENT, created_by=actor, apmc_id=apmc.id)
    agent = CommissionAgent(
        agent_code=next_id("agent", apmc.code), apmc_id=apmc.id, user_id=user.id if user else None,
        business_name=data["business_name"].strip(), contact_name=data["contact_name"].strip(), mobile=mobile,
        email=(data.get("email") or None), address=data.get("address"), licence_no=data["licence_no"].strip(),
        licence_valid_from=data.get("licence_valid_from"), licence_valid_to=data["licence_valid_to"],
        status=AgentStatus.PENDING)
    db.session.add(agent)
    db.session.flush()
    audit_service.log("agent_registered", "RECORD", agent, user=actor, remarks=agent.agent_code)
    return agent, temp


def update_agent(actor, agent, data):
    _require(actor)
    _apmc_for(actor, agent.apmc_id)
    mobile = _validate({**agent_to_dict(agent), **{k: v for k, v in data.items() if v is not None}}, existing=agent)
    changed = []
    for f in ("business_name", "contact_name", "email", "address", "licence_no", "licence_valid_from",
              "licence_valid_to"):
        if f in data and data[f] is not None and data[f] != getattr(agent, f):
            changed.append(f)
            setattr(agent, f, data[f].strip() if isinstance(data[f], str) else data[f])
    if data.get("mobile") is not None and mobile != agent.mobile:
        changed.append("mobile")
        agent.mobile = mobile
    if changed:
        audit_service.log("agent_updated", "RECORD", agent, user=actor, changes=changed)
    return agent


def agent_to_dict(a):
    return {f: getattr(a, f) for f in ("business_name", "contact_name", "mobile", "email", "address", "licence_no",
                                       "licence_valid_from", "licence_valid_to")}


def set_status(actor, agent, new_status, reason=None):
    _require(actor)
    _apmc_for(actor, agent.apmc_id)
    if new_status not in STATUS_FLOW.get(agent.status, set()):
        raise ValidationError(f"Cannot change an agent from {agent.status} to {new_status}")
    if new_status in (AgentStatus.SUSPENDED, AgentStatus.REJECTED) and not (reason or "").strip():
        raise ValidationError("A reason is required", details={"reason": "required"})
    if new_status == AgentStatus.APPROVED and not agent.licence_valid():
        raise ValidationError("The agent's licence is not valid; update the licence validity first")
    old = agent.status
    agent.status = new_status
    agent.status_reason = (reason or None) and reason[:255]
    if new_status == AgentStatus.APPROVED:
        agent.approved_by_id, agent.approved_at = actor.id, utcnow()
    audit_service.log(f"agent_{new_status.lower()}", "APPROVAL", agent, user=actor, remarks=f"{old}->{new_status} {reason or ''}")
    return agent


# ------------------------------------------------------------------ yard locations
def create_location(actor, data, apmc_id=None):
    _require(actor)
    apmc = _apmc_for(actor, apmc_id)
    yard = db.session.get(MarketYard, int(data["yard_id"])) if data.get("yard_id") else None
    errors = {}
    if yard is None or yard.apmc_id != apmc.id:
        errors["yard_id"] = "Select a yard of this APMC"
    code = (data.get("code") or "").strip().upper()
    if not code:
        errors["code"] = "required"
    if not (data.get("name") or "").strip():
        errors["name"] = "required"
    if data.get("location_type") and data["location_type"] not in LOCATION_TYPES:
        errors["location_type"] = "invalid"
    cap = data.get("capacity_qty")
    if cap is not None and cap <= 0:
        errors["capacity_qty"] = "must be greater than zero"
    if not errors and YardLocation.query.filter_by(yard_id=yard.id, code=code).first():
        errors["code"] = "This location code already exists in the yard"
    if errors:
        raise ValidationError("Please correct the highlighted fields", details=errors)
    loc = YardLocation(yard_id=yard.id, code=code, name=data["name"].strip(),
                       location_type=data.get("location_type") or "SHED", capacity_qty=cap)
    db.session.add(loc)
    db.session.flush()
    audit_service.log("yard_location_created", "RECORD", loc, user=actor, apmc_id=apmc.id, remarks=loc.label)
    return loc


def toggle_location(actor, location):
    _require(actor)
    _apmc_for(actor, location.yard.apmc_id)
    if location.active and physical_stock_at(location) > 0:
        raise ValidationError("Stock is still stored at this location; move it before deactivating")
    location.active = not location.active
    audit_service.log("yard_location_toggled", "RECORD", location, user=actor, apmc_id=location.yard.apmc_id,
                      remarks="active" if location.active else "inactive")
    return location


def physical_stock_at(location, agent_id=None):
    q = (db.session.query(db.func.coalesce(db.func.sum(
        InventoryBalance.unsold + InventoryBalance.reserved + InventoryBalance.sold_pending_weighment +
        InventoryBalance.sold_pending_dispatch), 0))
         .join(YardLot, YardLot.id == InventoryBalance.lot_id).filter(YardLot.location_id == location.id))
    if agent_id:
        q = q.filter(YardLot.agent_id == agent_id)
    return q.scalar() or 0


def authorize_location(actor, agent, location, valid_from=None, valid_to=None):
    _require(actor)
    _apmc_for(actor, agent.apmc_id)
    if location.yard.apmc_id != agent.apmc_id:
        raise ValidationError("The location belongs to a different APMC")
    valid_from = valid_from or date.today()
    if valid_to and valid_to < valid_from:
        raise ValidationError("End date must not be before the start date")
    if AgentLocation.query.filter_by(agent_id=agent.id, location_id=location.id, valid_from=valid_from).first():
        raise ValidationError("This authorisation already exists")
    al = AgentLocation(agent_id=agent.id, location_id=location.id, valid_from=valid_from, valid_to=valid_to)
    db.session.add(al)
    db.session.flush()
    audit_service.log("agent_location_authorized", "RECORD", al, user=actor, apmc_id=agent.apmc_id,
                      remarks=f"{agent.agent_code}@{location.code}")
    return al


def revoke_location(actor, assignment):
    _require(actor)
    agent = assignment.agent
    _apmc_for(actor, agent.apmc_id)
    if physical_stock_at(assignment.location, agent.id) > 0:
        raise ValidationError("This agent still holds stock at the location; transfer it before revoking")
    assignment.valid_to = date.today() - timedelta(days=1)
    audit_service.log("agent_location_revoked", "RECORD", assignment, user=actor, apmc_id=agent.apmc_id,
                      remarks=f"{agent.agent_code}@{assignment.location.code}")
    return assignment


def is_authorized(agent, location, on=None) -> bool:
    on = on or date.today()
    return any(al.location_id == location.id and al.valid_from <= on and (al.valid_to is None or al.valid_to >= on)
               for al in agent.locations)

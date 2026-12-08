"""Gate inward: one gate pass per vehicle arrival, many items (farmer x commodity x variety x commission agent).

Estimated weights are ESTIMATES - the verified weight is recorded later on the lot. Receiving the pass at the yard is
what creates the lots and credits the inventory.
"""
import re
from datetime import timedelta

from app.extensions import db
from app.models import Apmc, Commodity, Farmer, Gate, Variety, Vehicle
from app.models.yard import CommissionAgent, InwardGatePass, InwardItem, InwardStatus, YardLocation
from app.services import audit_service
from app.services.errors import LifecycleError, NotFound, PermissionDenied, ValidationError
from app.services.yard import access, agents, idempotency, lots, states
from app.services.yard.units import to_qtl
from app.utils.helpers import qty, to_decimal, to_int, utcnow
from app.utils.ids import next_id, year_scope

VEHICLE_RE = re.compile(r"^[A-Z0-9][A-Z0-9 -]{3,19}$")
PHONE_RE = re.compile(r"^[6-9]\d{9}$")


def normalize_vehicle(reg):
    return re.sub(r"\s+", " ", (reg or "").strip().upper())


def _need(actor, perm="yard.inward"):
    if not actor.can(perm):
        raise PermissionDenied("You do not have permission for gate inward operations")


def _apmc(actor, apmc_id=None):
    apmc_id = apmc_id or actor.apmc_id
    if not apmc_id:
        raise ValidationError("An APMC is required", details={"apmc_id": "required"})
    if actor.role != "admin" and actor.apmc_id and int(apmc_id) != actor.apmc_id:
        raise PermissionDenied("You can only operate your own APMC's gate")
    apmc = db.session.get(Apmc, int(apmc_id))
    if apmc is None:
        raise NotFound("APMC not found")
    return apmc


def _load_pass(ref):
    return db.session.get(InwardGatePass, int(ref))


def _validate_item(apmc, raw, i, errors):
    """Return a cleaned dict for one line, adding field errors keyed `item_<i>_<field>`."""
    e = lambda f, m: errors.setdefault(f"item_{i}_{f}", m)  # noqa: E731
    farmer = db.session.get(Farmer, to_int(raw.get("farmer_id"))) if to_int(raw.get("farmer_id")) else None
    if farmer is None:
        e("farmer_id", "Select a farmer")
    elif farmer.apmc_id != apmc.id or farmer.status != "APPROVED":
        e("farmer_id", "Farmer is not an approved farmer of this APMC")
    commodity = db.session.get(Commodity, to_int(raw.get("commodity_id"))) if to_int(raw.get("commodity_id")) else None
    if commodity is None or not commodity.active:
        e("commodity_id", "Select an active commodity")
    vid = to_int(raw.get("variety_id"))
    if vid and commodity is not None:
        v = db.session.get(Variety, vid)
        if v is None or v.commodity_id != commodity.id or not v.active:
            e("variety_id", "Variety does not belong to this commodity")
    agent = db.session.get(CommissionAgent, to_int(raw.get("agent_id"))) if to_int(raw.get("agent_id")) else None
    if agent is None:
        e("agent_id", "Select a commission agent")
    elif agent.apmc_id != apmc.id:
        e("agent_id", "Agent belongs to a different APMC")
    elif not agent.eligible:
        e("agent_id", f"{agent.business_name} is not eligible (registration status or licence validity)")
    loc = None
    lid = to_int(raw.get("location_id"))
    if lid:
        loc = db.session.get(YardLocation, lid)
        if loc is None or loc.yard.apmc_id != apmc.id or not loc.active:
            e("location_id", "Select an active yard location of this APMC")
            loc = None
        elif agent is not None and agent.apmc_id == apmc.id and not agents.is_authorized(agent, loc):
            e("location_id", f"{agent.business_name} is not authorised to hold stock at {loc.label}")
    bags = to_int(raw.get("bags"))
    if raw.get("bags") not in (None, "") and (bags is None or bags < 0):
        e("bags", "Enter a whole number of bags")
    est, bw = to_decimal(raw.get("estimated_qty")), to_decimal(raw.get("bag_weight_kg"))
    unit = (raw.get("unit") or "QTL").upper()
    q = None
    try:
        if est is not None and est > 0:
            q = to_qtl(est, unit)
        elif bags and bw and bw > 0:
            q = qty(bags * bw / 100)  # bag-based tracking: bags x kg per bag
        else:
            e("estimated_qty", "Enter the estimated quantity, or bags with the weight per bag")
    except ValidationError as ex:
        e("unit", ex.message)
    if q is not None and q <= 0:
        e("estimated_qty", "Quantity must be greater than zero")
    return {"farmer": farmer, "commodity": commodity, "variety_id": vid or None, "agent": agent, "location": loc,
            "bags": bags, "bag_weight_kg": bw if (bags and bw and bw > 0) else None, "qty": q,
            "remarks": (raw.get("remarks") or None)}


def register_inward(actor, data, items, idem_key=None, apmc_id=None):
    """Register one vehicle arrival with one or more farmer / commodity / agent lines. Returns the gate pass."""
    _need(actor)
    apmc = _apmc(actor, apmc_id)
    return idempotency.once(
        "yard.inward.register", idem_key, {"data": data, "items": items, "apmc": apmc.id},
        lambda: _register(actor, apmc, data, items), _load_pass, user=actor,
        ref_of=lambda r: str(r.id))[0]


def _register(actor, apmc, data, raw_items):
    errors = {}
    reg = normalize_vehicle(data.get("vehicle_reg_no"))
    if not reg:
        errors["vehicle_reg_no"] = "Enter the vehicle registration number"
    elif not VEHICLE_RE.match(reg):
        errors["vehicle_reg_no"] = "Use letters, digits, spaces or hyphens (e.g. MH-12-AB-1234)"
    phone = re.sub(r"\D", "", data.get("driver_phone") or "")
    if phone and not PHONE_RE.match(phone):
        errors["driver_phone"] = "Enter a valid 10-digit mobile number"
    arrived = data.get("arrived_at") or utcnow()
    if arrived > utcnow() + timedelta(minutes=10):
        errors["arrived_at"] = "Arrival time cannot be in the future"
    gate = None
    if data.get("gate_id"):
        gate = db.session.get(Gate, to_int(data["gate_id"]))
        if gate is None or gate.yard.apmc_id != apmc.id or gate.gate_type not in ("IN", "BOTH") or not gate.active:
            errors["gate_id"] = "Select an active inward gate of this APMC"
    if not raw_items:
        errors["items"] = "Add at least one farmer / commodity line"

    clean, seen = [], {}
    for i, raw in enumerate(raw_items or []):
        c = _validate_item(apmc, raw, i, errors)
        if c["farmer"] and c["commodity"] and c["agent"]:
            key = (c["farmer"].id, c["commodity"].id, c["variety_id"] or 0, c["agent"].id)
            if key in seen:
                errors[f"item_{i}_farmer_id"] = (f"Line {seen[key] + 1} already has this farmer, commodity and agent - "
                                                 f"combine the bags into one line")
            seen[key] = i
        clean.append(c)
    if errors:
        raise ValidationError("Please correct the highlighted fields", details=errors)

    if not errors:
        dup = (InwardGatePass.query.filter(InwardGatePass.vehicle_reg_no == reg, InwardGatePass.apmc_id == apmc.id,
                                           InwardGatePass.status.in_([InwardStatus.REGISTERED, InwardStatus.ALLOCATED]))
               .first())
        if dup:
            raise ValidationError(f"Vehicle {reg} already has an open gate pass ({dup.pass_no}); receive or cancel it "
                                  f"first", details={"vehicle_reg_no": f"open pass {dup.pass_no}"})

    compact = re.sub(r"[^A-Z0-9]", "", reg)
    vehicle = Vehicle.query.filter_by(reg_no=compact).first()
    gp = InwardGatePass(pass_no=next_id("inward", year_scope(apmc.code)), apmc_id=apmc.id,
                        gate_id=gate.id if gate else None, vehicle_reg_no=reg,
                        vehicle_type=(data.get("vehicle_type") or None), vehicle_id=vehicle.id if vehicle else None,
                        driver_name=(data.get("driver_name") or None), driver_phone=phone or None, arrived_at=arrived,
                        remarks=(data.get("remarks") or None), registered_by_id=actor.id)
    db.session.add(gp)
    db.session.flush()
    for c in clean:
        item = InwardItem(gate_pass_id=gp.id, farmer_id=c["farmer"].id, commodity_id=c["commodity"].id,
                          variety_id=c["variety_id"], agent_id=c["agent"].id,
                          location_id=c["location"].id if c["location"] else None, bags=c["bags"],
                          bag_weight_kg=c["bag_weight_kg"], estimated_qty=c["qty"], unit="QTL", remarks=c["remarks"])
        db.session.add(item)
    db.session.flush()
    _sync_status(gp)
    audit_service.log("inward_registered", "RECORD", gp, user=actor, apmc_id=apmc.id,
                      remarks=f"{gp.pass_no} {reg} {len(clean)} item(s)")
    return gp


def _active_items(gp):
    return [i for i in gp.items if i.status != InwardStatus.CANCELLED]


def _sync_status(gp):
    """REGISTERED until every live item has an agent AND a yard location, then ALLOCATED."""
    if gp.status in (InwardStatus.RECEIVED, InwardStatus.CANCELLED):
        return
    items = _active_items(gp)
    allocated = bool(items) and all(i.location_id for i in items)
    target = InwardStatus.ALLOCATED if allocated else InwardStatus.REGISTERED
    states.assert_transition("inward", gp.status, target)
    gp.status = target
    for i in items:
        i.status = target


def allocate_item(actor, item, agent_id=None, location_id=None):
    """Assign / change the commission agent and yard location of an inward line before the pass is received."""
    _need(actor)
    gp = item.gate_pass
    access.assert_apmc(gp.apmc_id, actor)
    if gp.status not in (InwardStatus.REGISTERED, InwardStatus.ALLOCATED):
        raise LifecycleError(f"{gp.pass_no} is {gp.status}; use a lot transfer to change custody after receipt")
    new_agent = item.agent
    agent_id, location_id = to_int(agent_id), to_int(location_id)
    if agent_id and agent_id != item.agent_id:
        new_agent = db.session.get(CommissionAgent, agent_id)
        if new_agent is None or new_agent.apmc_id != gp.apmc_id:
            raise ValidationError("Select a commission agent of this APMC", details={"agent_id": "invalid"})
        if not new_agent.eligible:
            raise ValidationError(f"{new_agent.business_name} is not eligible (registration status or licence)",
                                  details={"agent_id": "not eligible"})
        clash = next((o for o in _active_items(gp) if o.id != item.id and o.farmer_id == item.farmer_id and
                      o.commodity_id == item.commodity_id and o.variety_id == item.variety_id and
                      o.agent_id == new_agent.id), None)
        if clash:
            raise ValidationError("This farmer / commodity already has a line for that agent on this pass",
                                  details={"agent_id": "duplicate line"})
    loc = item.location
    if location_id:
        loc = db.session.get(YardLocation, location_id)
        if loc is None or loc.yard.apmc_id != gp.apmc_id or not loc.active:
            raise ValidationError("Select an active yard location of this APMC", details={"location_id": "invalid"})
    elif new_agent.id != item.agent_id:
        loc = None  # location authorisation is per agent - it must be chosen again
    if loc is not None and not agents.is_authorized(new_agent, loc):
        raise ValidationError(f"{new_agent.business_name} is not authorised to hold stock at {loc.label}",
                              details={"location_id": "not authorised for this agent"})
    old = (item.agent_id, item.location_id)
    # assign the relationships (not just the FK columns) so item.agent / item.location are never stale afterwards
    item.agent, item.location = new_agent, loc
    db.session.flush()
    _sync_status(gp)
    audit_service.log("inward_item_allocated", "RECORD", gp, user=actor, apmc_id=gp.apmc_id,
                      remarks=f"{gp.pass_no} item {item.id}: agent {old[0]}->{item.agent_id}, "
                              f"location {old[1]}->{item.location_id}")
    return item


def receive(actor, gp, locations=None, idem_key=None):
    """Mark the vehicle as received at the yard: creates one lot per item and credits the inventory (unsold)."""
    _need(actor)
    access.assert_apmc(gp.apmc_id, actor)
    return idempotency.once("yard.inward.receive", idem_key, {"pass": gp.id, "locations": locations or {}},
                            lambda: _receive(actor, gp, locations or {}), _load_pass, user=actor)[0]


def _receive(actor, gp, locations):
    if gp.status not in (InwardStatus.REGISTERED, InwardStatus.ALLOCATED):
        raise LifecycleError(f"{gp.pass_no} is {gp.status} and cannot be received")
    errors = {}
    for item in _active_items(gp):
        lid = to_int(locations.get(str(item.id)) or locations.get(item.id))
        if lid and lid != item.location_id:
            allocate_item(actor, item, location_id=lid)
        if not item.agent.eligible:
            errors[f"item_{item.id}"] = f"{item.agent.business_name} is no longer eligible (status / licence)"
        elif not item.location_id:
            errors[f"item_{item.id}"] = "Assign a yard location"
    if errors:
        raise ValidationError("Cannot receive the vehicle: every line needs an eligible agent and a yard location",
                              details=errors)
    states.assert_transition("inward", gp.status, InwardStatus.RECEIVED)
    created = [lots.create_from_item(item, actor) for item in _active_items(gp)]
    for item in _active_items(gp):
        item.status = InwardStatus.RECEIVED
    gp.status, gp.received_at, gp.received_by_id = InwardStatus.RECEIVED, utcnow(), actor.id
    audit_service.log("inward_received", "RECORD", gp, user=actor, apmc_id=gp.apmc_id,
                      remarks=f"{gp.pass_no}: {len(created)} lot(s) created")
    return gp


def cancel(actor, gp, reason):
    _need(actor)
    access.assert_apmc(gp.apmc_id, actor)
    if not (reason or "").strip():
        raise ValidationError("A reason is required", details={"reason": "required"})
    states.assert_transition("inward", gp.status, InwardStatus.CANCELLED)
    gp.status, gp.cancel_reason = InwardStatus.CANCELLED, reason.strip()[:255]
    for i in gp.items:
        i.status = InwardStatus.CANCELLED
    audit_service.log("inward_cancelled", "RECORD", gp, user=actor, apmc_id=gp.apmc_id, remarks=reason)
    return gp

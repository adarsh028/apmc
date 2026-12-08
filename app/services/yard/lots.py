"""Yard lots: created from received inward items, split by variety / quality, moved between locations / agents."""
from decimal import Decimal

from app.extensions import db
from app.models import Grade, Variety
from app.models.yard import CustodyHistory, YardLot, YardLotStatus
from app.services import audit_service
from app.services.errors import LifecycleError, PermissionDenied, ValidationError
from app.services.yard import access, agents, idempotency, inventory
from app.services.yard.inventory import TxnType
from app.services.yard.units import to_qtl
from app.utils.helpers import qty, to_decimal, to_int, utcnow
from app.utils.ids import next_id, year_scope


def _custody(lot, event, actor, reason, from_agent=None, to_agent=None, from_loc=None, to_loc=None):
    db.session.add(CustodyHistory(lot_id=lot.id, event=event, from_agent_id=from_agent, to_agent_id=to_agent,
                                  from_location_id=from_loc, to_location_id=to_loc, reason=(reason or None) and reason[:255],
                                  user_id=getattr(actor, "id", None), created_at=utcnow()))


def refresh_status(lot):
    """AVAILABLE while any stock is physically inside the APMC; CLOSED once everything is dispatched / returned."""
    if lot.status == YardLotStatus.CANCELLED:
        return lot
    bal = inventory.get_balance(lot)
    lot.status = YardLotStatus.AVAILABLE if bal.physical > 0 else YardLotStatus.CLOSED
    return lot


def create_from_item(item, actor):
    """Called when the gate pass is received at the yard: one lot per item, all stock `unsold`."""
    gp = item.gate_pass
    lot = YardLot(lot_no=next_id("yardlot", year_scope(gp.apmc.code)), apmc_id=gp.apmc_id, inward_item_id=item.id,
                  gate_pass_id=gp.id, farmer_id=item.farmer_id, agent_id=item.agent_id, commodity_id=item.commodity_id,
                  variety_id=item.variety_id, location_id=item.location_id, bags=item.bags,
                  estimated_qty=item.estimated_qty, unit="QTL", status=YardLotStatus.AVAILABLE)
    db.session.add(lot)
    db.session.flush()
    inventory.credit_inward(lot, item.estimated_qty, actor, "inward_item", item.id)
    _custody(lot, "INWARD", actor, f"Received on {gp.pass_no}", to_agent=item.agent_id, to_loc=item.location_id)
    audit_service.log("yard_lot_created", "RECORD", lot, user=actor, remarks=f"{lot.lot_no} from {gp.pass_no}")
    return lot


def _need(actor, *perms):
    if not any(actor.can(p) for p in perms):
        raise PermissionDenied("You do not have permission for this action")


def _load_lot(ref):
    return db.session.get(YardLot, int(ref))


# ------------------------------------------------------------------ split
def split_lot(actor, lot, parts, reason, idem_key=None):
    """Split off new lots (by variety / quality) from the UNSOLD stock of `lot`. The farmer, inward item, agent and
    location are preserved on every child; the parent keeps the remainder. Returns the list of child lots."""
    _need(actor, "yard.lot")
    access.assert_lot_access(lot, actor)
    return idempotency.once(
        "yard.lot.split", idem_key, {"lot": lot.id, "parts": parts, "reason": reason},
        lambda: _split(actor, lot, parts, reason, idem_key),
        lambda ref: [db.session.get(YardLot, int(x)) for x in ref.split(",")], user=actor,
        ref_of=lambda r: ",".join(str(c.id) for c in r))[0]


def _split(actor, lot, parts, reason, key):
    if not (reason or "").strip():
        raise ValidationError("A reason is required", details={"reason": "required"})
    if lot.status != YardLotStatus.AVAILABLE:
        raise LifecycleError(f"Lot {lot.lot_no} is {lot.status} and cannot be split")
    if not parts:
        raise ValidationError("Enter at least one part to split off")
    bal = inventory.get_balance(lot)
    errors, clean, total = {}, [], Decimal("0")
    for i, p in enumerate(parts):
        q = to_decimal(p.get("qty"))
        if q is None or q <= 0:
            errors[f"part_{i}_qty"] = "Enter a quantity greater than zero"
            continue
        q = to_qtl(q, p.get("unit") or "QTL")
        vid, gid = to_int(p.get("variety_id")), to_int(p.get("grade_id"))
        if vid:
            v = db.session.get(Variety, vid)
            if v is None or v.commodity_id != lot.commodity_id:
                errors[f"part_{i}_variety_id"] = "Variety does not belong to this commodity"
        if gid:
            g = db.session.get(Grade, gid)
            if g is None or g.commodity_id != lot.commodity_id:
                errors[f"part_{i}_grade_id"] = "Grade does not belong to this commodity"
        bags = to_int(p.get("bags"))
        if bags is not None and bags < 0:
            errors[f"part_{i}_bags"] = "cannot be negative"
        total += q
        clean.append({"qty": q, "variety_id": vid, "grade_id": gid, "bags": bags, "remarks": p.get("remarks")})
    if errors:
        raise ValidationError("Please correct the highlighted fields", details=errors)
    if total >= bal.unsold:
        raise ValidationError(
            f"Only {qty(bal.unsold)} qtl is unsold on {lot.lot_no}; the parts total {qty(total)} qtl and the parent "
            f"lot must keep some quantity", details={"part_0_qty": "exceeds unsold stock"})
    bag_total = sum(c["bags"] or 0 for c in clean)
    if lot.bags is not None and bag_total > lot.bags:
        raise ValidationError(f"The parts use {bag_total} bags but the lot has only {lot.bags}")

    verified = bool(bal.base_is_verified)
    children = []
    for i, c in enumerate(clean):
        # estimated share: proportional when the lot is already verified, so the item's total estimate is preserved
        if verified and lot.verified_qty:
            est = qty(c["qty"] * lot.estimated_qty / lot.verified_qty)
        else:
            est = c["qty"]
        child = YardLot(lot_no=next_id("yardlot", year_scope(lot.apmc.code)), apmc_id=lot.apmc_id,
                        inward_item_id=lot.inward_item_id, gate_pass_id=lot.gate_pass_id, parent_lot_id=lot.id,
                        farmer_id=lot.farmer_id, agent_id=lot.agent_id, commodity_id=lot.commodity_id,
                        variety_id=c["variety_id"] or lot.variety_id, grade_id=c["grade_id"] or lot.grade_id,
                        location_id=lot.location_id, bags=c["bags"], estimated_qty=est,
                        verified_qty=c["qty"] if verified else None, unit="QTL", status=YardLotStatus.AVAILABLE,
                        remarks=c["remarks"])
        db.session.add(child)
        db.session.flush()
        inventory.split_out(lot, child, c["qty"], actor, reason, key=f"{key}:{i}" if key else None)
        lot.estimated_qty = qty(lot.estimated_qty - est)
        if verified and lot.verified_qty is not None:
            lot.verified_qty = qty(lot.verified_qty - c["qty"])
        if lot.bags is not None and c["bags"]:
            lot.bags -= c["bags"]
        _custody(child, "SPLIT", actor, f"Split from {lot.lot_no}: {reason}", to_agent=lot.agent_id,
                 to_loc=lot.location_id)
        children.append(child)
    _custody(lot, "SPLIT", actor, f"Split into {', '.join(c.lot_no for c in children)}: {reason}",
             from_agent=lot.agent_id, to_agent=lot.agent_id, from_loc=lot.location_id, to_loc=lot.location_id)
    audit_service.log("yard_lot_split", "RECORD", lot, user=actor,
                      remarks=f"{lot.lot_no} -> {', '.join(c.lot_no for c in children)}")
    return children


# ------------------------------------------------------------------ custody / location
def transfer(actor, lot, agent_id=None, location_id=None, reason=None, idem_key=None):
    """Move a lot to another yard location and / or another commission agent."""
    _need(actor, "yard.lot")
    access.assert_lot_access(lot, actor)
    return idempotency.once(
        "yard.lot.transfer", idem_key, {"lot": lot.id, "agent": agent_id, "location": location_id, "reason": reason},
        lambda: _transfer(actor, lot, agent_id, location_id, reason, idem_key), _load_lot, user=actor)[0]


def _transfer(actor, lot, agent_id, location_id, reason, key):
    from app.models.yard import CommissionAgent, YardLocation

    if not (reason or "").strip():
        raise ValidationError("A reason is required", details={"reason": "required"})
    if lot.status != YardLotStatus.AVAILABLE:
        raise LifecycleError(f"Lot {lot.lot_no} is {lot.status} and cannot be transferred")
    agent_id, location_id = to_int(agent_id), to_int(location_id)
    new_agent = lot.agent
    if agent_id and agent_id != lot.agent_id:
        if not actor.can("agent.manage"):
            raise PermissionDenied("Only the APMC can change the commission agent holding a lot")
        new_agent = db.session.get(CommissionAgent, agent_id)
        if new_agent is None or new_agent.apmc_id != lot.apmc_id:
            raise ValidationError("Select a commission agent of this APMC", details={"agent_id": "invalid"})
        if not new_agent.eligible:
            raise ValidationError(f"{new_agent.business_name} is not eligible (status / licence)",
                                  details={"agent_id": "not eligible"})
        bal = inventory.get_balance(lot)
        if bal.reserved > 0 or bal.sold_pending_weighment > 0 or bal.sold_pending_dispatch > 0:
            raise ValidationError("Stock is reserved or sold; the agent cannot change until it is dispatched or released")
    new_loc = lot.location
    if location_id and location_id != lot.location_id:
        new_loc = db.session.get(YardLocation, location_id)
        if new_loc is None or new_loc.yard.apmc_id != lot.apmc_id or not new_loc.active:
            raise ValidationError("Select an active yard location of this APMC", details={"location_id": "invalid"})
    if new_agent.id == lot.agent_id and (new_loc is None or new_loc.id == lot.location_id):
        raise ValidationError("Nothing to change: choose a different agent or location")
    if new_loc is None or not agents.is_authorized(new_agent, new_loc):
        raise ValidationError(f"{new_agent.business_name} is not authorised to hold stock at "
                              f"{new_loc.label if new_loc else 'an unassigned location'}",
                              details={"location_id": "not authorised for this agent"})
    old_agent, old_loc = lot.agent_id, lot.location_id
    event = "TRANSFER_AGENT" if new_agent.id != old_agent else "TRANSFER_LOCATION"
    # assign the relationships (not just the FK columns) so lot.agent / lot.location are never stale afterwards
    lot.agent, lot.location = new_agent, new_loc
    db.session.flush()
    _custody(lot, event, actor, reason, old_agent, new_agent.id, old_loc, new_loc.id)
    inventory.record_custody_event(
        lot, TxnType.AGENT_ALLOCATION if event == "TRANSFER_AGENT" else TxnType.LOCATION_TRANSFER, actor, reason,
        {"from_agent": old_agent, "to_agent": new_agent.id, "from_location": old_loc, "to_location": new_loc.id},
        key=key and f"{key}:custody")
    audit_service.log("yard_lot_transferred", "RECORD", lot, user=actor, remarks=f"{event} {reason}")
    return lot


# ------------------------------------------------------------------ verification / quality
def record_verified_quantity(actor, lot, verified_qty, reason="Inward verification weighment", idem_key=None):
    """Record the verified weight of a lot. The difference to the estimate is booked as a WEIGHMENT_ADJUSTMENT in the
    ledger; the estimate itself is preserved on the lot and the inward item."""
    _need(actor, "yard.lot", "yard.weigh")
    access.assert_lot_access(lot, actor)
    return idempotency.once(
        "yard.lot.verify", idem_key, {"lot": lot.id, "qty": str(verified_qty)},
        lambda: _verify(actor, lot, verified_qty, reason, idem_key), _load_lot, user=actor)[0]


def _verify(actor, lot, verified_qty, reason, key):
    v = to_decimal(verified_qty)
    if v is None or v <= 0:
        raise ValidationError("Enter the verified quantity in quintals", details={"verified_qty": "must be > 0"})
    v = qty(v)
    if lot.status != YardLotStatus.AVAILABLE:
        raise LifecycleError(f"Lot {lot.lot_no} is {lot.status}")
    bal = inventory.get_balance(lot)
    diff = qty(v - bal.base_qty)
    inventory.adjust_base(lot, diff, TxnType.WEIGHMENT_ADJUSTMENT, reason, actor, "yard_lot", lot.id,
                          key=key and f"{key}:verify", verified_base=True,
                          meta={"estimated": str(lot.estimated_qty), "verified": str(v)})
    lot.verified_qty = v
    audit_service.log("yard_lot_verified", "RECORD", lot, user=actor,
                      remarks=f"verified {v} qtl (estimated {lot.estimated_qty}, difference {diff})")
    return lot


def update_quality(actor, lot, variety_id=None, grade_id=None):
    _need(actor, "yard.lot")
    access.assert_lot_access(lot, actor)
    vid, gid = to_int(variety_id), to_int(grade_id)
    if vid:
        v = db.session.get(Variety, vid)
        if v is None or v.commodity_id != lot.commodity_id:
            raise ValidationError("Variety does not belong to this commodity", details={"variety_id": "invalid"})
        lot.variety_id = vid
    if gid:
        g = db.session.get(Grade, gid)
        if g is None or g.commodity_id != lot.commodity_id:
            raise ValidationError("Grade does not belong to this commodity", details={"grade_id": "invalid"})
        lot.grade_id = gid
    audit_service.log("yard_lot_quality_updated", "RECORD", lot, user=actor)
    return lot

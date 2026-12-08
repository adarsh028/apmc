"""Yard Trade - gate inward, commission agents, custody (spec scenarios 1 and 2)."""
from datetime import date, datetime, timedelta

import pytest

from app.models.yard import AgentStatus, InwardGatePass, InwardItem, YardLot
from app.services.errors import LifecycleError, PermissionDenied, ValidationError
from app.services.yard import access, agents, gate
from app.services.yard.idempotency import IdempotencyConflict


def _spec_example(yard):
    return yard.register([
        yard.item(yard.fa, "WHT", yard.a1, "A1", 5, bags=10),
        yard.item(yard.fa, "JWR", yard.a2, "B1", 2.5, bags=5),
        yard.item(yard.fb, "RIC", yard.a1, "A1", 10, bags=20),
        yard.item(yard.fc, "TUR", yard.a3, "C1", 7.5, bags=15),
    ], vehicle="MH-12-AB-9999")


def test_scenario1_multiple_farmers_one_vehicle_one_pass(yard, db):
    before = InwardGatePass.query.count()
    gp = _spec_example(yard)
    assert InwardGatePass.query.count() == before + 1
    assert gp.pass_no.startswith("IGP-AMT001-")
    assert len(gp.items) == 4
    assert {i.farmer_id for i in gp.items} == {yard.fa.id, yard.fb.id, yard.fc.id}
    assert gp.total_bags == 50
    assert float(gp.total_estimated_qty) == 25.0
    # Farmer A brought two commodities: separate lines, independent ownership
    assert sorted(i.commodity.code for i in gp.items if i.farmer_id == yard.fa.id) == ["JWR", "WHT"]
    assert gp.status == "ALLOCATED"  # every line already has agent + location

    gate.receive(yard.gateop, gp)
    lots = YardLot.query.filter_by(gate_pass_id=gp.id).all()
    assert len(lots) == 4 and len({lt.lot_no for lt in lots}) == 4
    assert {(lt.farmer_id, lt.commodity.code) for lt in lots} == {
        (yard.fa.id, "WHT"), (yard.fa.id, "JWR"), (yard.fb.id, "RIC"), (yard.fc.id, "TUR")}
    assert all(lt.gate_pass_id == gp.id and lt.balance.unsold == lt.estimated_qty for lt in lots)
    assert gp.status == "RECEIVED" and all(i.status == "RECEIVED" for i in gp.items)


def test_scenario2_commodities_to_different_agents_track_custody_and_location(yard, db):
    gp = _spec_example(yard)
    gate.receive(yard.gateop, gp)
    by = {(lt.farmer_id, lt.commodity.code): lt for lt in YardLot.query.filter_by(gate_pass_id=gp.id)}
    assert by[(yard.fa.id, "WHT")].agent_id == yard.a1.id and by[(yard.fa.id, "WHT")].location_id == yard.loc["A1"].id
    assert by[(yard.fa.id, "JWR")].agent_id == yard.a2.id and by[(yard.fa.id, "JWR")].location_id == yard.loc["B1"].id
    assert by[(yard.fc.id, "TUR")].agent_id == yard.a3.id
    for lot in by.values():
        h = lot.custody.all()
        assert [x.event for x in h] == ["INWARD"]
        assert h[0].to_agent_id == lot.agent_id and h[0].to_location_id == lot.location_id


def test_pass_numbers_are_unique(yard):
    a = yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1")])
    b = yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1")])
    assert a.pass_no != b.pass_no


def test_estimate_is_not_the_verified_weight(yard):
    lot = yard.lot(qty=40)
    assert lot.verified_qty is None
    assert lot.balance.is_provisional and lot.balance.base_is_verified is False


def test_bag_based_quantity(yard):
    gp = yard.register([{"farmer_id": yard.fa.id, "commodity_id": yard.c["WHT"].id, "agent_id": yard.a1.id,
                         "bags": 30, "bag_weight_kg": 50}])
    it = gp.items[0]
    assert float(it.estimated_qty) == 15.0 and it.bags == 30 and float(it.bag_weight_kg) == 50.0
    assert gp.status == "REGISTERED"  # no location yet


def test_unit_conversion_kg_and_mt(yard):
    gp = yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1", 2500, unit="KG"),
                        yard.item(yard.fb, "WHT", yard.a1, "A1", 1.5, unit="MT")])
    assert sorted(float(i.estimated_qty) for i in gp.items) == [15.0, 25.0]


@pytest.mark.parametrize("mutate,field", [
    (lambda y, it: it.update(estimated_qty=0), "estimated_qty"),
    (lambda y, it: it.update(estimated_qty=None, bags=None), "estimated_qty"),
    (lambda y, it: it.update(farmer_id=None), "farmer_id"),
    (lambda y, it: it.update(variety_id=y.c["TUR"].varieties.first().id), "variety_id"),
    (lambda y, it: it.update(location_id=y.loc["B1"].id), "location_id"),  # agent1 is not authorised at B1
])
def test_line_validation(yard, mutate, field):
    it = yard.item(yard.fa, "WHT", yard.a1, "A1", 10)
    mutate(yard, it)
    with pytest.raises(ValidationError) as ei:
        yard.register([it])
    assert f"item_0_{field}" in ei.value.details


def test_duplicate_line_rejected_but_other_agent_allowed(yard):
    with pytest.raises(ValidationError) as ei:
        yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1"), yard.item(yard.fa, "WHT", yard.a1, "A1")])
    assert "item_1_farmer_id" in ei.value.details
    gp = yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1"), yard.item(yard.fa, "WHT", yard.a2, "B1")])
    assert len(gp.items) == 2  # same farmer + commodity, different agent => separate line (business rule 6)


def test_header_validation(yard):
    with pytest.raises(ValidationError) as ei:
        yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1")], vehicle="??")
    assert "vehicle_reg_no" in ei.value.details
    with pytest.raises(ValidationError) as ei:
        yard.register([], vehicle="MH-12-ZZ-1")
    assert "items" in ei.value.details
    with pytest.raises(ValidationError) as ei:
        yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1")], driver_phone="12345")
    assert "driver_phone" in ei.value.details


def test_ineligible_agent_cannot_receive_stock(yard, db):
    yard.a1.licence_valid_to = date.today() - timedelta(days=1)
    db.session.flush()
    with pytest.raises(ValidationError) as ei:
        yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1")])
    assert "item_0_agent_id" in ei.value.details
    yard.a1.licence_valid_to = date.today() + timedelta(days=30)
    agents.set_status(yard.officer, yard.a1, AgentStatus.SUSPENDED, "audit")
    with pytest.raises(ValidationError):
        yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1")])


def test_open_pass_blocks_duplicate_arrival_of_same_vehicle(yard):
    yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1")], vehicle="MH-12-DD-1111")
    with pytest.raises(ValidationError) as ei:
        yard.register([yard.item(yard.fb, "WHT", yard.a1, "A1")], vehicle="mh-12-dd-1111")
    assert "vehicle_reg_no" in ei.value.details


def test_scenario16_double_submit_is_idempotent(yard, db):
    items = [yard.item(yard.fa, "WHT", yard.a1, "A1")]
    n = InwardGatePass.query.count()
    at = datetime.utcnow() - timedelta(minutes=30)  # a real double submit posts identical values
    a = yard.register(items, vehicle="MH-12-EE-2222", key="form-123", arrived_at=at)
    b = yard.register(items, vehicle="MH-12-EE-2222", key="form-123", arrived_at=at)
    assert a.id == b.id and InwardGatePass.query.count() == n + 1
    with pytest.raises(IdempotencyConflict):
        yard.register([yard.item(yard.fb, "WHT", yard.a1, "A1", 99)], vehicle="MH-12-EE-2222", key="form-123",
                      arrived_at=at)
    # receive twice with the same key creates the lots once
    gate.receive(yard.gateop, a, idem_key="rcv-1")
    lots = YardLot.query.filter_by(gate_pass_id=a.id).count()
    gate.receive(yard.gateop, a, idem_key="rcv-1")
    assert YardLot.query.filter_by(gate_pass_id=a.id).count() == lots == 1
    with pytest.raises(LifecycleError):
        gate.receive(yard.gateop, a)  # no key: the state machine still refuses a second receipt


def test_allocation_flow_registered_to_allocated_to_received(yard):
    gp = yard.register([yard.item(yard.fa, "WHT", yard.a1)])  # no location
    assert gp.status == "REGISTERED"
    with pytest.raises(ValidationError):
        gate.receive(yard.gateop, gp)
    gate.allocate_item(yard.gateop, gp.items[0], location_id=yard.loc["A2"].id)
    assert gp.status == "ALLOCATED" and gp.items[0].status == "ALLOCATED"
    with pytest.raises(ValidationError):  # agent2 is not authorised at A2
        gate.allocate_item(yard.gateop, gp.items[0], agent_id=yard.a2.id, location_id=yard.loc["A2"].id)
    gate.allocate_item(yard.gateop, gp.items[0], agent_id=yard.a3.id, location_id=yard.loc["A2"].id)  # agent3 is
    assert gp.items[0].agent_id == yard.a3.id
    gate.receive(yard.gateop, gp)
    assert gp.items[0].lots[0].agent_id == yard.a3.id
    with pytest.raises(LifecycleError):
        gate.allocate_item(yard.gateop, gp.items[0], location_id=yard.loc["A1"].id)


def test_receive_can_supply_missing_locations(yard):
    gp = yard.register([yard.item(yard.fa, "WHT", yard.a1)])
    gate.receive(yard.gateop, gp, locations={str(gp.items[0].id): yard.loc["A1"].id})
    assert gp.status == "RECEIVED" and gp.items[0].lots[0].location_id == yard.loc["A1"].id


def test_cancel_before_receipt_only(yard):
    gp = yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1")])
    with pytest.raises(ValidationError):
        gate.cancel(yard.gateop, gp, "")
    gate.cancel(yard.gateop, gp, "Vehicle left without unloading")
    assert gp.status == "CANCELLED" and all(i.status == "CANCELLED" for i in gp.items)
    with pytest.raises(LifecycleError):
        gate.receive(yard.gateop, gp)
    done = yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1")])
    gate.receive(yard.gateop, done)
    with pytest.raises(LifecycleError):
        gate.cancel(yard.gateop, done, "too late")


def test_role_permissions(yard, users):
    with pytest.raises(PermissionDenied):
        gate.register_inward(users.farmer, {"vehicle_reg_no": "MH-12-ZZ-0001"}, [])
    with pytest.raises(PermissionDenied):
        gate.register_inward(users.agent1, {"vehicle_reg_no": "MH-12-ZZ-0001"}, [])
    assert users.gateop.can("yard.inward") and not users.gateop.can("yard.stock_approve")
    assert users.weigher.can("yard.weigh") and not users.weigher.can("yard.inward")


def test_commission_agent_cannot_see_another_agents_records(yard, users):
    lot1 = yard.lot(qty=10, agent=yard.a1, loc="A1")
    lot2 = yard.lot(qty=10, agent=yard.a2, loc="B1")
    assert access.can_see_lot(lot1, users.agent1) and not access.can_see_lot(lot2, users.agent1)
    with pytest.raises(PermissionDenied):
        access.assert_lot_access(lot2, users.agent1)
    seen = {lt.id for lt in access.scope_lots(YardLot.query, users.agent1)}
    assert lot1.id in seen and lot2.id not in seen
    # a pass with lines for two agents shows each agent only their own line
    gp = yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1"), yard.item(yard.fb, "RIC", yard.a2, "B1")])
    assert [i.agent_id for i in access.visible_items(gp, users.agent1)] == [yard.a1.id]
    assert [i.agent_id for i in access.visible_items(gp, users.agent2)] == [yard.a2.id]
    assert [i.agent_id for i in access.visible_items(gp, users.officer)] == [yard.a1.id, yard.a2.id]
    other = yard.register([yard.item(yard.fa, "WHT", yard.a3, "C1")])
    with pytest.raises(PermissionDenied):
        access.assert_pass_access(other, users.agent1)


def test_farmer_sees_only_own_produce(yard, users):
    lot_a = yard.lot(qty=10, farmer=yard.fa)
    lot_b = yard.lot(qty=10, farmer=yard.fb)
    ids = {lt.id for lt in access.scope_lots(YardLot.query, users.farmer)}
    assert lot_a.id in ids and lot_b.id not in ids
    assert not access.can_see_lot(lot_b, users.farmer)


def test_agent_registry_rules(yard, users):
    with pytest.raises(PermissionDenied):
        agents.create_agent(users.gateop, {})
    with pytest.raises(ValidationError) as ei:
        agents.create_agent(users.officer, {"business_name": "X"})
    assert {"contact_name", "licence_no", "licence_valid_to"} <= set(ei.value.details)
    with pytest.raises(ValidationError) as ei:  # licence numbers are unique
        agents.create_agent(users.officer, {"business_name": "Dup", "contact_name": "D", "licence_no": yard.a1.licence_no,
                                            "licence_valid_to": date.today() + timedelta(days=9)})
    assert "licence_no" in ei.value.details
    ag, temp = agents.create_agent(users.officer, {"business_name": "New Adat", "contact_name": "N Person",
                                                   "mobile": "9811111111", "licence_no": "AMT/CA/2026/777",
                                                   "licence_valid_to": date.today() + timedelta(days=300),
                                                   "username": "agent9"})
    assert ag.status == "PENDING" and ag.user.role == "commission_agent" and temp
    with pytest.raises(ValidationError):  # pending agents hold no stock
        yard.register([yard.item(yard.fa, "WHT", ag, None)])
    agents.set_status(users.officer, ag, "APPROVED")
    loc = agents.create_location(users.officer, {"yard_id": yard.loc["A1"].yard_id, "code": "Z9", "name": "Shed Z"})
    al = agents.authorize_location(users.officer, ag, loc)
    assert agents.is_authorized(ag, loc)
    agents.revoke_location(users.officer, al)
    assert not agents.is_authorized(ag, loc)


def test_cannot_revoke_location_while_agent_holds_stock_there(yard, users):
    yard.lot(qty=5, agent=yard.a1, loc="A1")
    al = next(x for x in yard.a1.locations if x.location_id == yard.loc["A1"].id)
    with pytest.raises(ValidationError):
        agents.revoke_location(users.officer, al)
    with pytest.raises(ValidationError):
        agents.toggle_location(users.officer, yard.loc["A1"])


def test_seeded_demo_arrival_matches_the_spec_example(yard):
    gp = InwardGatePass.query.filter_by(vehicle_reg_no="MH-12-AB-1234").one()
    assert gp.status == "RECEIVED" and len(gp.items) == 4
    assert InwardItem.query.filter_by(gate_pass_id=gp.id).count() == 4


def test_allocation_checks_the_location_against_the_current_agent(yard):
    """Regression: after changing the agent, a later location change must be authorised for the NEW agent."""
    gp = yard.register([yard.item(yard.fa, "WHT", yard.a1, "A1")])
    it = gp.items[0]
    gate.allocate_item(yard.gateop, it, agent_id=yard.a3.id)  # agent change clears the location
    assert it.agent_id == yard.a3.id and it.location_id is None and gp.status == "REGISTERED"
    with pytest.raises(ValidationError):  # agent3 is authorised at C1 / A2 only - agent1's A1 must not be accepted
        gate.allocate_item(yard.gateop, it, location_id=yard.loc["A1"].id)
    gate.allocate_item(yard.gateop, it, location_id=yard.loc["C1"].id)
    assert gp.status == "ALLOCATED"

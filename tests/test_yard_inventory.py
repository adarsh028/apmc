"""Yard Trade - inventory buckets, ledger, verification, splitting, custody transfer, stock corrections."""
from decimal import Decimal

import pytest

from app.models.yard import YardLot
from app.models.yard_ledger import InventoryLedgerImmutableError, InventoryTransaction
from app.services.errors import LifecycleError, PermissionDenied, ValidationError
from app.services.yard import adjustments, inventory, lots
from app.services.yard.inventory import DuplicateTransaction, InsufficientStock, TxnType

D = Decimal


def _bal(lot):
    return inventory.get_balance(lot)


def test_inward_credits_unsold_and_writes_ledger(yard):
    lot = yard.lot(qty=100)
    b = _bal(lot)
    assert (b.unsold, b.reserved, b.dispatched, b.returned) == (D("100"), 0, 0, 0)
    assert b.physical == D("100") and b.discrepancy == 0 and b.is_provisional
    t = InventoryTransaction.query.filter_by(lot_id=lot.id).one()
    assert t.txn_type == "INWARD" and t.to_bucket == "unsold" and t.qty == D("100") and t.user_id == yard.gateop.id
    assert t.source_type == "inward_item" and t.balance_after["unsold"] == "100.000"


def test_move_is_atomic_and_never_negative(yard):
    lot = yard.lot(qty=100)
    inventory.move(lot, "unsold", "reserved", 60, TxnType.RESERVE, actor=yard.officer)
    b = _bal(lot)
    assert (b.unsold, b.reserved) == (D("40"), D("60")) and b.discrepancy == 0
    with pytest.raises(InsufficientStock):
        inventory.move(lot, "unsold", "reserved", 40.001, TxnType.RESERVE, actor=yard.officer)
    b = _bal(lot)
    assert (b.unsold, b.reserved) == (D("40"), D("60"))  # failed move changed nothing
    with pytest.raises(ValidationError):
        inventory.move(lot, "unsold", "reserved", 0, TxnType.RESERVE)
    with pytest.raises(ValidationError):
        inventory.move(lot, "unsold", "unsold", 1, TxnType.RESERVE)


def test_decimal_drift_cannot_break_the_zero_boundary(yard):
    lot = yard.lot(qty=0.3)
    for q in ("0.1", "0.1", "0.1"):
        inventory.move(lot, "unsold", "reserved", q, TxnType.RESERVE)
    b = _bal(lot)
    assert b.unsold == D("0.000") and b.reserved == D("0.300")
    with pytest.raises(InsufficientStock):
        inventory.move(lot, "unsold", "reserved", "0.001", TxnType.RESERVE)


def test_scenario15_spec_example_physical_dispatched_returned(yard):
    """100 verified: 70 sold, 50 dispatched, 20 sold-pending-dispatch, 25 unsold, 5 returned => physical 45."""
    lot = yard.lot(qty=100)
    lots.record_verified_quantity(yard.weigher, lot, 100)
    inventory.move(lot, "unsold", "reserved", 70, TxnType.RESERVE)
    inventory.move(lot, "reserved", "sold_pending_weighment", 70, TxnType.SALE)
    inventory.move(lot, "sold_pending_weighment", "sold_pending_dispatch", 70, TxnType.WEIGHMENT_ADJUSTMENT)
    inventory.move(lot, "sold_pending_dispatch", "dispatched", 50, TxnType.DISPATCH)
    inventory.move(lot, "unsold", "returned", 5, TxnType.FARMER_RETURN)
    b = _bal(lot)
    assert (b.unsold, b.sold_pending_dispatch, b.dispatched, b.returned) == (D("25"), D("20"), D("50"), D("5"))
    assert b.physical == D("45")  # unsold + reserved + sold pending dispatch
    assert b.accounted == D("100") and b.expected == D("100") and b.discrepancy == 0
    assert not b.is_provisional
    assert inventory.check_lot(lot)["discrepancy"] == 0


def test_selling_does_not_reduce_physical_stock(yard):
    lot = yard.lot(qty=50)
    before = _bal(lot).physical
    inventory.move(lot, "unsold", "reserved", 50, TxnType.RESERVE)
    inventory.move(lot, "reserved", "sold_pending_weighment", 50, TxnType.SALE)
    assert _bal(lot).physical == before == D("50")


def test_verification_books_the_difference_and_keeps_the_estimate(yard):
    lot = yard.lot(qty=100)
    lots.record_verified_quantity(yard.weigher, lot, 98)
    b = _bal(lot)
    assert (b.unsold, b.base_qty, b.base_is_verified, b.net_adjustment) == (D("98"), D("98"), True, 0)
    assert lot.verified_qty == D("98") and lot.estimated_qty == D("100")
    t = InventoryTransaction.query.filter_by(lot_id=lot.id, txn_type="WEIGHMENT_ADJUSTMENT").one()
    assert t.qty == D("-2") and t.meta["estimated"] == "100.000" and t.meta["verified"] == "98.000"
    lots.record_verified_quantity(yard.weigher, lot, 103)
    assert _bal(lot).unsold == D("103") and _bal(lot).discrepancy == 0


def test_verification_cannot_cut_stock_that_is_already_sold(yard):
    lot = yard.lot(qty=100)
    inventory.move(lot, "unsold", "reserved", 60, TxnType.RESERVE)
    with pytest.raises(InsufficientStock):
        lots.record_verified_quantity(yard.weigher, lot, 30)
    assert _bal(lot).unsold == D("40") and not _bal(lot).base_is_verified


def test_ledger_is_append_only(yard, db):
    lot = yard.lot(qty=10)
    t = InventoryTransaction.query.filter_by(lot_id=lot.id).first()
    t.qty = D("999")
    with pytest.raises(InventoryLedgerImmutableError):
        db.session.flush()
    db.session.rollback()
    t = InventoryTransaction.query.first()
    db.session.delete(t)
    with pytest.raises(InventoryLedgerImmutableError):
        db.session.flush()
    db.session.rollback()


def test_duplicate_transaction_key_is_refused(yard):
    lot = yard.lot(qty=10)
    inventory.move(lot, "unsold", "reserved", 4, TxnType.RESERVE, key="RES:auction:1")
    with pytest.raises(DuplicateTransaction):
        inventory.move(lot, "unsold", "reserved", 4, TxnType.RESERVE, key="RES:auction:1")
    assert _bal(lot).reserved == D("4")


def test_split_preserves_ownership_inward_reference_and_totals(yard):
    lot = yard.lot(qty=100, farmer=yard.fa, agent=yard.a1, loc="A1")
    item = lot.inward_item
    tur_v = yard.c["WHT"].varieties.all()
    kids = lots.split_lot(yard.a1.user, lot, [{"qty": 40, "variety_id": tur_v[1].id, "bags": 0},
                                              {"qty": 30, "remarks": "Grade B"}], "Separate by variety")
    assert len(kids) == 2 and lot.estimated_qty == D("30")
    for k in kids:
        assert (k.farmer_id, k.agent_id, k.location_id, k.inward_item_id, k.gate_pass_id, k.parent_lot_id) == (
            lot.farmer_id, lot.agent_id, lot.location_id, lot.inward_item_id, lot.gate_pass_id, lot.id)
        assert _bal(k).unsold == k.estimated_qty and _bal(k).discrepancy == 0
        assert [h.event for h in k.custody] == ["SPLIT"]
    assert kids[0].variety_id == tur_v[1].id and kids[1].variety_id == lot.variety_id
    # the item's estimate is exactly accounted for across the parent and its children
    assert sum(lt.estimated_qty for lt in YardLot.query.filter_by(inward_item_id=item.id)) == item.estimated_qty
    assert sum(_bal(lt).base_qty for lt in YardLot.query.filter_by(inward_item_id=item.id)) == D("100")
    assert _bal(lot).unsold == D("30") and _bal(lot).discrepancy == 0
    types = [t.txn_type for t in InventoryTransaction.query.filter_by(lot_id=lot.id)]
    assert types.count("LOT_SPLIT_OUT") == 2


def test_split_of_a_verified_lot_keeps_verified_and_estimated_shares(yard):
    lot = yard.lot(qty=100)
    lots.record_verified_quantity(yard.weigher, lot, 80)
    kid = lots.split_lot(yard.officer, lot, [{"qty": 20}], "Quality split")[0]
    assert kid.verified_qty == D("20") and kid.estimated_qty == D("25")  # 100 est : 80 verified => 25 : 20
    assert lot.verified_qty == D("60") and lot.estimated_qty == D("75")
    assert _bal(kid).base_is_verified and _bal(kid).discrepancy == 0 and _bal(lot).discrepancy == 0


def test_split_guards(yard):
    lot = yard.lot(qty=100, agent=yard.a1)
    with pytest.raises(ValidationError):
        lots.split_lot(yard.officer, lot, [{"qty": 100}], "all of it")  # parent must keep a remainder
    with pytest.raises(ValidationError):
        lots.split_lot(yard.officer, lot, [{"qty": 0}], "zero")
    with pytest.raises(ValidationError):
        lots.split_lot(yard.officer, lot, [{"qty": 10}], "")
    with pytest.raises(ValidationError) as ei:
        lots.split_lot(yard.officer, lot, [{"qty": 10, "variety_id": yard.c["TUR"].varieties.first().id}], "x")
    assert "part_0_variety_id" in ei.value.details
    inventory.move(lot, "unsold", "reserved", 95, TxnType.RESERVE)
    with pytest.raises(ValidationError):  # only UNSOLD stock can be split off
        lots.split_lot(yard.officer, lot, [{"qty": 10}], "reserved stock")
    with pytest.raises(PermissionDenied):
        lots.split_lot(yard.gateop, lot, [{"qty": 1}], "no permission")
    with pytest.raises(PermissionDenied):  # another agent cannot split this agent's lot
        lots.split_lot(yard.a2.user, lot, [{"qty": 1}], "not mine")


def test_split_is_idempotent(yard):
    lot = yard.lot(qty=100)
    a = lots.split_lot(yard.officer, lot, [{"qty": 10}], "dup", idem_key="split-1")
    b = lots.split_lot(yard.officer, lot, [{"qty": 10}], "dup", idem_key="split-1")
    assert [x.id for x in a] == [x.id for x in b] and _bal(lot).unsold == D("90")


def test_location_transfer_requires_authorised_location_and_is_audited(yard):
    lot = yard.lot(qty=20, agent=yard.a1, loc="A1")
    with pytest.raises(ValidationError):
        lots.transfer(yard.a1.user, lot, location_id=yard.loc["B1"].id, reason="move")  # agent1 not authorised at B1
    lots.transfer(yard.a1.user, lot, location_id=yard.loc["A2"].id, reason="Shed full")
    assert lot.location_id == yard.loc["A2"].id
    ev = lot.custody.all()[-1]
    assert (ev.event, ev.from_location_id, ev.to_location_id) == ("TRANSFER_LOCATION", yard.loc["A1"].id, yard.loc["A2"].id)
    t = InventoryTransaction.query.filter_by(lot_id=lot.id, txn_type="LOCATION_TRANSFER").one()
    assert t.qty == D("20") and t.meta["to_location"] == yard.loc["A2"].id
    with pytest.raises(ValidationError):
        lots.transfer(yard.a1.user, lot, reason="nothing changes")


def test_agent_change_needs_the_apmc_and_free_stock(yard):
    lot = yard.lot(qty=20, agent=yard.a1, loc="A2")
    with pytest.raises(PermissionDenied):
        lots.transfer(yard.a1.user, lot, agent_id=yard.a3.id, reason="hand over")
    inventory.move(lot, "unsold", "reserved", 5, TxnType.RESERVE)
    with pytest.raises(ValidationError):
        lots.transfer(yard.officer, lot, agent_id=yard.a3.id, location_id=yard.loc["A2"].id, reason="x")
    inventory.move(lot, "reserved", "unsold", 5, TxnType.RELEASE)
    lots.transfer(yard.officer, lot, agent_id=yard.a3.id, location_id=yard.loc["A2"].id, reason="Agent retired")
    assert lot.agent_id == yard.a3.id and lot.inward_item.agent_id == yard.a1.id  # inward record is history
    assert [h.event for h in lot.custody] == ["INWARD", "TRANSFER_AGENT"]
    with pytest.raises(ValidationError):  # agent2 holds no authorisation at A2
        lots.transfer(yard.officer, lot, agent_id=yard.a2.id, location_id=yard.loc["A2"].id, reason="x")


def test_stock_correction_maker_checker(yard):
    lot = yard.lot(qty=50)
    adj = adjustments.request_adjustment(yard.officer, lot, -3, "SHRINKAGE", "Moisture loss in storage")
    assert adj.status == "PENDING" and _bal(lot).unsold == D("50")  # nothing moves before approval
    with pytest.raises(PermissionDenied):
        adjustments.decide(yard.officer, adj, True)  # requester cannot approve own request
    with pytest.raises(PermissionDenied):
        adjustments.decide(yard.gateop, adj, True)
    adjustments.decide(yard.officer2, adj, True, "ok")
    b = _bal(lot)
    assert (adj.status, b.unsold, b.net_adjustment, b.base_qty) == ("APPROVED", D("47"), D("-3"), D("50"))
    assert b.discrepancy == 0 and b.physical == D("47")
    t = InventoryTransaction.query.filter_by(lot_id=lot.id, txn_type="STOCK_CORRECTION").one()
    assert t.qty == D("-3") and "SHRINKAGE" in t.reason and t.source_id == adj.id
    with pytest.raises(LifecycleError):
        adjustments.decide(yard.officer2, adj, True)


def test_stock_correction_cannot_make_stock_negative_or_use_wrong_sign(yard):
    lot = yard.lot(qty=10)
    inventory.move(lot, "unsold", "reserved", 8, TxnType.RESERVE)
    adj = adjustments.request_adjustment(yard.officer, lot, -5, "LOSS", "Theft")
    with pytest.raises(InsufficientStock):
        adjustments.decide(yard.officer2, adj, True)
    assert _bal(lot).unsold == D("2") and adj.status == "PENDING"
    with pytest.raises(ValidationError) as ei:
        adjustments.request_adjustment(yard.officer2, lot, 4, "DAMAGE", "wrong sign")
    assert "delta_qty" in ei.value.details
    adjustments.decide(yard.officer2, adj, False, "Not substantiated")
    assert adj.status == "REJECTED" and _bal(lot).unsold == D("2")
    found = adjustments.request_adjustment(yard.officer, lot, 1.5, "FOUND", "Recounted")
    adjustments.decide(yard.officer2, found, True)
    assert _bal(lot).unsold == D("3.5") and _bal(lot).net_adjustment == D("1.5") and _bal(lot).discrepancy == 0


def test_closing_the_lot_when_nothing_is_left(yard):
    lot = yard.lot(qty=5)
    adj = adjustments.request_adjustment(yard.officer, lot, -5, "LOSS", "Fire")
    adjustments.decide(yard.officer2, adj, True)
    assert lot.status == "CLOSED"


def test_totals_aggregate_every_bucket(yard):
    a = yard.lot(qty=30)
    b = yard.lot(qty=20, farmer=yard.fb, agent=yard.a2, loc="B1")
    inventory.move(a, "unsold", "reserved", 10, TxnType.RESERVE)
    inventory.move(b, "unsold", "returned", 5, TxnType.FARMER_RETURN)
    from app.models.yard_ledger import InventoryBalance

    t = inventory.totals(InventoryBalance.query.filter(InventoryBalance.lot_id.in_([a.id, b.id])))
    assert (t["unsold"], t["reserved"], t["returned"], t["physical"]) == (D("35"), D("10"), D("5"), D("45"))
    assert t["base_qty"] == D("50")

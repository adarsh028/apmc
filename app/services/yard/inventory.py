"""THE only writer of yard inventory. Every stock movement is one conditional UPDATE plus one append-only ledger row.

Buckets (mutually exclusive, never double counted):
    unsold | reserved | sold_pending_weighment | sold_pending_dispatch | dispatched | returned
Physical stock inside the APMC = unsold + reserved + sold_pending_weighment + sold_pending_dispatch.
Identity checked after every movement and by reconciliation:
    base_qty + net_adjustment == sum(all buckets)       (base = verified inward qty, else the estimate -> PROVISIONAL)

Selling does NOT reduce physical stock; only an exit-confirmed dispatch (-> dispatched) or a farmer return
(-> returned) does.
"""
from decimal import Decimal

from sqlalchemy import func, update

from app.extensions import db
from app.models.yard_ledger import BUCKETS, PHYSICAL_BUCKETS, InventoryBalance, InventoryTransaction
from app.services.errors import ServiceError, ValidationError
from app.utils.helpers import qty, utcnow


class TxnType:
    INWARD = "INWARD"
    AGENT_ALLOCATION = "AGENT_ALLOCATION"
    LOCATION_TRANSFER = "LOCATION_TRANSFER"
    LOT_SPLIT_OUT = "LOT_SPLIT_OUT"
    LOT_SPLIT_IN = "LOT_SPLIT_IN"
    RESERVE = "RESERVE"
    RELEASE = "RELEASE"
    SALE = "SALE"
    WEIGHMENT_ADJUSTMENT = "WEIGHMENT_ADJUSTMENT"
    DISPATCH = "DISPATCH"
    FARMER_RETURN = "FARMER_RETURN"
    STOCK_CORRECTION = "STOCK_CORRECTION"


class InsufficientStock(ServiceError):
    status_code = 409


class DuplicateTransaction(ServiceError):
    status_code = 409


def _q(v) -> Decimal:
    v = qty(v)
    return v


def _positive(v, what="Quantity") -> Decimal:
    v = _q(v)
    if v <= 0:
        raise ValidationError(f"{what} must be greater than zero", details={"qty": "must be > 0"})
    return v


def get_balance(lot) -> InventoryBalance:
    bal = InventoryBalance.query.filter_by(lot_id=lot.id).first()
    if bal is None:
        raise ServiceError(f"Lot {lot.lot_no} has no inventory balance")
    return bal


def _refresh(bal):
    db.session.expire(bal)
    return bal


def _check_idem(key):
    if key and InventoryTransaction.query.filter_by(idempotency_key=key).first():
        raise DuplicateTransaction("This stock movement was already recorded", code="DUPLICATE_TRANSACTION")


def _append(lot, txn_type, qty_, from_bucket, to_bucket, source_type, source_id, actor, reason, key, meta=None):
    bal = get_balance(lot)
    txn = InventoryTransaction(
        txn_type=txn_type, lot_id=lot.id, from_bucket=from_bucket, to_bucket=to_bucket, qty=qty_,
        source_type=source_type, source_id=source_id, user_id=getattr(actor, "id", None),
        reason=(reason or None) and reason[:255], idempotency_key=key, balance_after=bal.as_dict(), meta=meta,
        created_at=utcnow())
    db.session.add(txn)
    db.session.flush()
    assert_invariant(bal)
    return txn


def assert_invariant(bal):
    d = qty(bal.discrepancy)
    if d != 0:
        raise ServiceError(f"Inventory identity violated for lot_id={bal.lot_id}: discrepancy {d} qtl",
                           code="INVENTORY_DISCREPANCY")


def credit_inward(lot, quantity, actor, source_type="inward_item", source_id=None, reason="Commodity inward",
                  key=None, verified=False):
    """First movement of a lot: creates its balance with all stock `unsold`."""
    quantity = _positive(quantity)
    key = key or f"INWARD:{source_type}:{source_id}:{lot.id}"
    _check_idem(key)
    bal = InventoryBalance(lot_id=lot.id, unsold=quantity, base_qty=quantity, base_is_verified=verified, version=1)
    db.session.add(bal)
    db.session.flush()
    return _append(lot, TxnType.INWARD, quantity, None, "unsold", source_type, source_id, actor, reason, key)


def move(lot, from_bucket, to_bucket, quantity, txn_type, source_type=None, source_id=None, actor=None, reason=None,
         key=None, meta=None):
    """Atomically move `quantity` from one bucket to another. Raises InsufficientStock instead of going negative."""
    if from_bucket not in BUCKETS or to_bucket not in BUCKETS or from_bucket == to_bucket:
        raise ValidationError("Invalid inventory bucket movement")
    quantity = _positive(quantity)
    _check_idem(key)
    t = InventoryBalance.__table__
    frm, to = t.c[from_bucket], t.c[to_bucket]
    res = db.session.execute(
        update(t).where(t.c.lot_id == lot.id, func.round(frm, 3) >= quantity)
        .values({from_bucket: func.round(frm - quantity, 3), to_bucket: func.round(to + quantity, 3),
                 "version": t.c.version + 1, "updated_at": utcnow()}))
    if res.rowcount != 1:
        raise InsufficientStock(
            f"Only {qty(getattr(get_balance(lot), from_bucket))} qtl is {from_bucket.replace('_', ' ')} on {lot.lot_no}; "
            f"cannot move {quantity} qtl", code="INSUFFICIENT_STOCK",
            details={"lot": lot.lot_no, "bucket": from_bucket, "requested": str(quantity)})
    _refresh(get_balance(lot))
    return _append(lot, txn_type, quantity, from_bucket, to_bucket, source_type, source_id, actor, reason, key, meta)


def adjust_base(lot, delta, txn_type, reason, actor, source_type=None, source_id=None, key=None, verified_base=None,
                meta=None):
    """Change total stock under the identity - only through verification (base moves) or an approved correction
    (net_adjustment moves). `delta` is signed and is applied to `unsold`; it can never take unsold below zero."""
    delta = _q(delta)
    if delta == 0 and verified_base is None:
        raise ValidationError("Adjustment quantity cannot be zero")
    _check_idem(key)
    t = InventoryBalance.__table__
    values = {"unsold": func.round(t.c.unsold + delta, 3), "version": t.c.version + 1, "updated_at": utcnow()}
    if verified_base is not None:
        values["base_qty"] = func.round(t.c.base_qty + delta, 3)
        values["base_is_verified"] = True
    else:
        values["net_adjustment"] = func.round(t.c.net_adjustment + delta, 3)
    cond = [t.c.lot_id == lot.id]
    if delta < 0:
        cond.append(func.round(t.c.unsold, 3) >= -delta)
    res = db.session.execute(update(t).where(*cond).values(values))
    if res.rowcount != 1:
        raise InsufficientStock(
            f"Cannot reduce {lot.lot_no} by {-delta} qtl: only {qty(get_balance(lot).unsold)} qtl is unsold",
            code="INSUFFICIENT_STOCK", details={"lot": lot.lot_no, "requested": str(delta)})
    _refresh(get_balance(lot))
    return _append(lot, txn_type, delta, None, "unsold", source_type, source_id, actor, reason, key, meta)


def record_custody_event(lot, txn_type, actor, reason, meta, source_type="yard_lot", source_id=None, key=None):
    """Zero-movement ledger row for allocation / location transfer: records the physical stock the event covered."""
    _check_idem(key)
    bal = get_balance(lot)
    return _append(lot, txn_type, bal.physical, None, None, source_type, source_id or lot.id, actor, reason, key, meta)


def split_out(parent, child, quantity, actor, reason, key=None):
    """Carve `quantity` of UNSOLD stock out of `parent` into the (new, empty-balance) `child` lot, keeping the identity
    intact on both: parent base shrinks by the same amount as parent unsold."""
    quantity = _positive(quantity)
    _check_idem(key)
    t = InventoryBalance.__table__
    parent_bal = get_balance(parent)
    res = db.session.execute(
        update(t).where(t.c.lot_id == parent.id, func.round(t.c.unsold, 3) >= quantity,
                        func.round(t.c.base_qty, 3) > quantity)
        .values(unsold=func.round(t.c.unsold - quantity, 3), base_qty=func.round(t.c.base_qty - quantity, 3),
                version=t.c.version + 1, updated_at=utcnow()))
    if res.rowcount != 1:
        raise InsufficientStock(
            f"Cannot split {quantity} qtl from {parent.lot_no}: only {qty(parent_bal.unsold)} qtl is unsold and at "
            f"least some quantity must stay in the parent lot", code="INSUFFICIENT_STOCK")
    _refresh(parent_bal)
    verified = bool(parent_bal.base_is_verified)
    db.session.add(InventoryBalance(lot_id=child.id, unsold=quantity, base_qty=quantity, base_is_verified=verified,
                                    version=1))
    db.session.flush()
    out = _append(parent, TxnType.LOT_SPLIT_OUT, quantity, "unsold", None, "yard_lot", child.id, actor, reason,
                  f"{key}:out" if key else None, {"child": child.lot_no})
    _append(child, TxnType.LOT_SPLIT_IN, quantity, None, "unsold", "yard_lot", parent.id, actor, reason,
            f"{key}:in" if key else None, {"parent": parent.lot_no})
    return out


# ----------------------------------------------------------------- read side
def physical_stock(bal) -> Decimal:
    return qty(sum((getattr(bal, b) or 0 for b in PHYSICAL_BUCKETS), 0))


def check_lot(lot) -> dict:
    bal = get_balance(lot)
    return {"lot": lot.lot_no, "expected": qty(bal.expected), "accounted": qty(bal.accounted),
            "discrepancy": qty(bal.discrepancy), "provisional": bal.is_provisional}


def totals(query=None):
    """Aggregate every bucket over (optionally filtered) balances. `query` selects InventoryBalance rows."""
    cols = [func.coalesce(func.sum(getattr(InventoryBalance, b)), 0) for b in BUCKETS]
    cols += [func.coalesce(func.sum(InventoryBalance.net_adjustment), 0),
             func.coalesce(func.sum(InventoryBalance.base_qty), 0)]
    q = db.session.query(*cols)
    if query is not None:
        ids = query.with_entities(InventoryBalance.id).subquery()
        q = q.filter(InventoryBalance.id.in_(db.session.query(ids.c.id)))
    row = q.one()
    out = {b: qty(row[i]) for i, b in enumerate(BUCKETS)}
    out["net_adjustment"] = qty(row[len(BUCKETS)])
    out["base_qty"] = qty(row[len(BUCKETS) + 1])
    out["physical"] = qty(sum(out[b] for b in PHYSICAL_BUCKETS))
    return out


# ----------------------------------------------------------------- DB-level append-only guard
TRIGGERS_SQLITE = [
    """CREATE TRIGGER IF NOT EXISTS inventory_transactions_no_update BEFORE UPDATE ON inventory_transactions
       BEGIN SELECT RAISE(ABORT, 'inventory_transactions is append-only'); END;""",
    """CREATE TRIGGER IF NOT EXISTS inventory_transactions_no_delete BEFORE DELETE ON inventory_transactions
       BEGIN SELECT RAISE(ABORT, 'inventory_transactions is append-only'); END;""",
]
TRIGGERS_POSTGRES = [
    """CREATE OR REPLACE FUNCTION inventory_transactions_immutable() RETURNS trigger AS $$
       BEGIN RAISE EXCEPTION 'inventory_transactions is append-only'; END; $$ LANGUAGE plpgsql;""",
    "DROP TRIGGER IF EXISTS inventory_transactions_no_modify ON inventory_transactions;",
    """CREATE TRIGGER inventory_transactions_no_modify BEFORE UPDATE OR DELETE ON inventory_transactions
       FOR EACH ROW EXECUTE FUNCTION inventory_transactions_immutable();""",
]


def install_db_triggers():
    """For databases built with create_all (init-db, tests); migrations install the same triggers themselves."""
    from sqlalchemy import text

    dialect = db.engine.dialect.name
    stmts = TRIGGERS_SQLITE if dialect == "sqlite" else TRIGGERS_POSTGRES if dialect == "postgresql" else []
    with db.engine.begin() as conn:
        for s in stmts:
            conn.execute(text(s))

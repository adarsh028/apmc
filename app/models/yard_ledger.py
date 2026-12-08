"""Yard Trade - inventory balances, the append-only inventory ledger, stock corrections and idempotency keys."""
from sqlalchemy import event

from app.extensions import db
from app.models.base import Quantity, SerializeMixin, TimestampMixin

BUCKETS = ("unsold", "reserved", "sold_pending_weighment", "sold_pending_dispatch", "dispatched", "returned")
PHYSICAL_BUCKETS = ("unsold", "reserved", "sold_pending_weighment", "sold_pending_dispatch")


class InventoryBalance(TimestampMixin, db.Model):
    """One row per yard lot. Buckets are mutually exclusive; they are only ever written by
    `services.yard.inventory` through atomic conditional UPDATE statements (never by ORM attribute assignment)."""

    __tablename__ = "inventory_balances"
    id = db.Column(db.Integer, primary_key=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("yard_lots.id"), unique=True, nullable=False)
    unsold = db.Column(Quantity, nullable=False, default=0)
    reserved = db.Column(Quantity, nullable=False, default=0)
    sold_pending_weighment = db.Column(Quantity, nullable=False, default=0)
    sold_pending_dispatch = db.Column(Quantity, nullable=False, default=0)
    dispatched = db.Column(Quantity, nullable=False, default=0)
    returned = db.Column(Quantity, nullable=False, default=0)
    net_adjustment = db.Column(Quantity, nullable=False, default=0)  # signed, approved corrections only
    base_qty = db.Column(Quantity, nullable=False, default=0)  # verified inward qty, else the estimate
    base_is_verified = db.Column(db.Boolean, nullable=False, default=False)
    version = db.Column(db.Integer, nullable=False, default=1)
    __table_args__ = (
        db.CheckConstraint("round(unsold, 3) >= 0", name="unsold_nonneg"),
        db.CheckConstraint("round(reserved, 3) >= 0", name="reserved_nonneg"),
        db.CheckConstraint("round(sold_pending_weighment, 3) >= 0", name="spw_nonneg"),
        db.CheckConstraint("round(sold_pending_dispatch, 3) >= 0", name="spd_nonneg"),
        db.CheckConstraint("round(dispatched, 3) >= 0", name="dispatched_nonneg"),
        db.CheckConstraint("round(returned, 3) >= 0", name="returned_nonneg"),
    )

    @property
    def physical(self):
        """Stock physically inside the APMC = unsold + reserved + sold pending weighment + sold pending dispatch."""
        return sum((getattr(self, b) or 0 for b in PHYSICAL_BUCKETS), 0)

    @property
    def bucket_values(self):
        """The six mutually exclusive buckets as a dict (what templates and aggregate totals share)."""
        return {b: getattr(self, b) or 0 for b in BUCKETS}

    @property
    def accounted(self):
        return sum((getattr(self, b) or 0 for b in BUCKETS), 0)

    @property
    def expected(self):
        """base + approved net adjustments - what every bucket must add up to."""
        return (self.base_qty or 0) + (self.net_adjustment or 0)

    @property
    def discrepancy(self):
        return self.accounted - self.expected

    @property
    def is_provisional(self):
        return not self.base_is_verified

    def as_dict(self):
        return {b: str(getattr(self, b) or 0) for b in BUCKETS} | {"net_adjustment": str(self.net_adjustment or 0),
                                                                    "base_qty": str(self.base_qty or 0)}


class InventoryTransaction(db.Model):
    """Append-only inventory ledger. Every stock movement and custody event lands here."""

    __tablename__ = "inventory_transactions"
    id = db.Column(db.Integer, primary_key=True)
    txn_type = db.Column(db.String(24), nullable=False, index=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("yard_lots.id"), nullable=False, index=True)
    from_bucket = db.Column(db.String(24))
    to_bucket = db.Column(db.String(24))
    qty = db.Column(Quantity, nullable=False)  # signed for adjustments, otherwise > 0
    source_type = db.Column(db.String(24))
    source_id = db.Column(db.Integer)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    reason = db.Column(db.String(255))
    idempotency_key = db.Column(db.String(120), unique=True)
    balance_after = db.Column(db.JSON)
    meta = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, nullable=False, index=True)

    lot = db.relationship("YardLot")
    user = db.relationship("User")


class InventoryLedgerImmutableError(Exception):
    pass


@event.listens_for(InventoryTransaction, "before_update")
def _block_txn_update(mapper, connection, target):
    raise InventoryLedgerImmutableError("The inventory ledger is append-only; updates are not permitted.")


@event.listens_for(InventoryTransaction, "before_delete")
def _block_txn_delete(mapper, connection, target):
    raise InventoryLedgerImmutableError("The inventory ledger is append-only; deletes are not permitted.")


class StockAdjustment(TimestampMixin, SerializeMixin, db.Model):
    """Maker-checker stock correction (loss, damage, shrinkage, found stock)."""

    __tablename__ = "stock_adjustments"
    id = db.Column(db.Integer, primary_key=True)
    adj_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("yard_lots.id"), nullable=False, index=True)
    delta_qty = db.Column(Quantity, nullable=False)  # signed
    reason_code = db.Column(db.String(16), nullable=False)  # LOSS DAMAGE SHRINKAGE FOUND CORRECTION
    reason = db.Column(db.String(255), nullable=False)
    status = db.Column(db.String(10), default="PENDING", nullable=False, index=True)  # PENDING APPROVED REJECTED
    requested_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    decided_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    decided_at = db.Column(db.DateTime)
    decision_note = db.Column(db.String(255))
    __table_args__ = (db.CheckConstraint("delta_qty <> 0", name="delta_nonzero"),)

    lot = db.relationship("YardLot")
    requested_by = db.relationship("User", foreign_keys=[requested_by_id])
    decided_by = db.relationship("User", foreign_keys=[decided_by_id])


class IdempotencyKey(db.Model):
    """Replay protection for critical operations. Inserted in the same transaction as the operation itself,
    so a failed operation leaves no key behind and can be retried."""

    __tablename__ = "idempotency_keys"
    id = db.Column(db.Integer, primary_key=True)
    scope = db.Column(db.String(60), nullable=False)
    key = db.Column(db.String(120), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    request_hash = db.Column(db.String(64), nullable=False)
    result_ref = db.Column(db.String(120))
    created_at = db.Column(db.DateTime, nullable=False)
    __table_args__ = (db.UniqueConstraint("scope", "key", name="uq_idempotency_scope_key"),)

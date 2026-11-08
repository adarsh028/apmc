"""Module 12 - Payment and Settlement."""
from app.extensions import db
from app.models.base import Money, SerializeMixin, TimestampMixin


class Payment(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "payments"
    id = db.Column(db.Integer, primary_key=True)
    txn_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    order_id = db.Column(db.Integer, db.ForeignKey("sale_orders.id"), nullable=False, index=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey("buyers.id"), nullable=False, index=True)
    amount = db.Column(Money, nullable=False)
    method = db.Column(db.String(8), nullable=False)  # UPI NEFT RTGS NETBANK DEPOSIT
    gateway = db.Column(db.String(20), default="simulated")
    gateway_order_id = db.Column(db.String(64), index=True)
    gateway_ref = db.Column(db.String(64), index=True)  # UTR / bank reference
    payer_vpa = db.Column(db.String(80))
    status = db.Column(db.String(10), default="INITIATED", index=True)  # INITIATED PENDING SUCCESS FAILED REFUNDED
    escrow_status = db.Column(db.String(10), default="NONE")  # NONE HELD RELEASED REFUNDED PARTIAL
    attempts = db.Column(db.Integer, default=1)
    failure_reason = db.Column(db.String(255))
    paid_at = db.Column(db.DateTime)
    released_at = db.Column(db.DateTime)
    reconciled = db.Column(db.Boolean, default=False)
    reconciled_at = db.Column(db.DateTime)

    order = db.relationship("SaleOrder")
    buyer = db.relationship("Buyer")
    events = db.relationship("PaymentEvent", backref="payment", lazy="dynamic", order_by="PaymentEvent.id")


class PaymentEvent(db.Model):
    """Signed webhook / callback events received from the gateway."""

    __tablename__ = "payment_events"
    id = db.Column(db.Integer, primary_key=True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id"), nullable=True, index=True)
    event = db.Column(db.String(40), nullable=False)
    payload = db.Column(db.JSON)
    signature = db.Column(db.String(128))
    signature_valid = db.Column(db.Boolean)
    processed = db.Column(db.Boolean, default=False)
    received_at = db.Column(db.DateTime, nullable=False)


class Settlement(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "settlements"
    id = db.Column(db.Integer, primary_key=True)
    settlement_no = db.Column(db.String(40), unique=True, nullable=False)
    order_id = db.Column(db.Integer, db.ForeignKey("sale_orders.id"), nullable=False, index=True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id"))
    beneficiary_type = db.Column(db.String(12), nullable=False)  # FARMER APMC TRANSPORTER
    beneficiary_id = db.Column(db.Integer, nullable=False)
    beneficiary_name = db.Column(db.String(150))
    bank_account_id = db.Column(db.Integer, db.ForeignKey("bank_accounts.id"))
    gross_amount = db.Column(Money, nullable=False)
    deductions = db.Column(Money, default=0)
    net_amount = db.Column(Money, nullable=False)
    breakdown = db.Column(db.JSON)
    status = db.Column(db.String(12), default="PENDING", index=True)  # PENDING ON_HOLD PROCESSING PAID FAILED
    hold_reason = db.Column(db.String(255))
    payout_ref = db.Column(db.String(64))
    paid_at = db.Column(db.DateTime)
    approved_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    attempts = db.Column(db.Integer, default=0)
    failure_reason = db.Column(db.String(255))

    order = db.relationship("SaleOrder", backref=db.backref("settlements", lazy="dynamic"))


class Refund(TimestampMixin, db.Model):
    __tablename__ = "refunds"
    id = db.Column(db.Integer, primary_key=True)
    refund_no = db.Column(db.String(40), unique=True, nullable=False)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id"), nullable=False, index=True)
    amount = db.Column(Money, nullable=False)
    reason = db.Column(db.String(255), nullable=False)
    status = db.Column(db.String(12), default="PENDING")  # PENDING PROCESSED FAILED
    gateway_ref = db.Column(db.String(64))
    requested_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    processed_at = db.Column(db.DateTime)

    payment = db.relationship("Payment", backref=db.backref("refunds", lazy="dynamic"))


class ReconciliationRun(db.Model):
    __tablename__ = "reconciliation_runs"
    id = db.Column(db.Integer, primary_key=True)
    run_at = db.Column(db.DateTime, nullable=False)
    run_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    checked = db.Column(db.Integer, default=0)
    matched = db.Column(db.Integer, default=0)
    mismatched = db.Column(db.Integer, default=0)
    details = db.Column(db.JSON)

"""Module 4 - Buyer and Trader Management."""
from app.extensions import db
from app.models.base import Money, SerializeMixin, TimestampMixin


class Buyer(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "buyers"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=True)
    buyer_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    buyer_type = db.Column(db.String(12), nullable=False)  # INDIVIDUAL TRADER PROCESSOR WHOLESALER EXPORTER RETAILER
    entity_type = db.Column(db.String(12), default="INDIVIDUAL")  # INDIVIDUAL | ORGANIZATION
    business_name = db.Column(db.String(150), nullable=False, index=True)
    contact_name = db.Column(db.String(120), nullable=False)
    mobile = db.Column(db.String(15))
    email = db.Column(db.String(120))
    address = db.Column(db.String(255))
    district = db.Column(db.String(80))
    state = db.Column(db.String(80))
    pincode = db.Column(db.String(10))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    pan_masked = db.Column(db.String(12))
    gstin = db.Column(db.String(15))  # GSTIN is public business data
    licence_no = db.Column(db.String(40), index=True)
    licence_valid_from = db.Column(db.Date)
    licence_valid_to = db.Column(db.Date)
    licence_category = db.Column(db.String(20))
    credit_limit = db.Column(Money, default=0)
    security_deposit = db.Column(Money, default=0)  # current available deposit balance
    blocked_amount = db.Column(Money, default=0)  # held for open bids / unpaid orders
    status = db.Column(db.String(12), default="PENDING", index=True)  # PENDING APPROVED SUSPENDED BLACKLISTED REJECTED
    status_reason = db.Column(db.String(255))
    approved_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_at = db.Column(db.DateTime)

    user = db.relationship("User", foreign_keys=[user_id])
    apmc = db.relationship("Apmc")
    ledger = db.relationship("BuyerLedgerEntry", backref="buyer", lazy="dynamic", order_by="BuyerLedgerEntry.id")

    @property
    def available_limit(self):
        return float(self.credit_limit or 0) + float(self.security_deposit or 0) - float(self.blocked_amount or 0)

    def licence_valid(self, on=None):
        from datetime import date

        on = on or date.today()
        return bool(self.licence_valid_to and self.licence_valid_to >= on and
                    (self.licence_valid_from is None or self.licence_valid_from <= on))

    def __str__(self):
        return f"{self.business_name} ({self.buyer_code})"


class BuyerLedgerEntry(db.Model):
    """Deposit / credit ledger of a buyer."""

    __tablename__ = "buyer_ledger"
    id = db.Column(db.Integer, primary_key=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey("buyers.id"), nullable=False, index=True)
    entry_type = db.Column(db.String(16), nullable=False)  # DEPOSIT WITHDRAW BLOCK UNBLOCK FORFEIT CREDIT_LIMIT
    amount = db.Column(Money, nullable=False)
    reference = db.Column(db.String(64))
    deposit_balance = db.Column(Money)
    blocked_balance = db.Column(Money)
    note = db.Column(db.String(255))
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, nullable=False)

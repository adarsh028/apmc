"""Module 11 - Transaction and Sale Management."""
from app.extensions import db
from app.models.base import Money, Quantity, SerializeMixin, TimestampMixin


class SaleStatus:
    CREATED = "CREATED"
    PAYMENT_PENDING = "PAYMENT_PENDING"
    PAYMENT_AUTHORIZED = "PAYMENT_AUTHORIZED"
    IN_TRANSIT = "IN_TRANSIT"
    DELIVERED = "DELIVERED"
    SETTLED = "SETTLED"
    DISPUTED = "DISPUTED"
    CANCELLED = "CANCELLED"
    ALL = [CREATED, PAYMENT_PENDING, PAYMENT_AUTHORIZED, IN_TRANSIT, DELIVERED, SETTLED, DISPUTED, CANCELLED]


class SaleOrder(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "sale_orders"
    id = db.Column(db.Integer, primary_key=True)
    order_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    auction_id = db.Column(db.Integer, db.ForeignKey("auctions.id"), nullable=False, unique=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("produce_lots.id"), nullable=False, index=True)
    seal_id = db.Column(db.Integer, db.ForeignKey("seals.id"), nullable=False, index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey("buyers.id"), nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    commodity_id = db.Column(db.Integer, db.ForeignKey("commodities.id"), nullable=False)
    quantity = db.Column(Quantity, nullable=False)
    unit = db.Column(db.String(8), default="QTL")
    unit_price = db.Column(Money, nullable=False)
    gross_amount = db.Column(Money, nullable=False)
    # buyer-side
    market_fee = db.Column(Money, default=0)
    statutory_charges = db.Column(Money, default=0)
    gst_on_fee = db.Column(Money, default=0)
    transport_charges = db.Column(Money, default=0)
    buyer_payable = db.Column(Money, nullable=False)
    # farmer-side
    handling_charges = db.Column(Money, default=0)
    weighing_charges = db.Column(Money, default=0)
    other_deductions = db.Column(Money, default=0)
    farmer_net = db.Column(Money, nullable=False)
    fee_snapshot = db.Column(db.JSON)  # historical rate snapshot used for this sale
    delivery_address = db.Column(db.String(255))
    delivery_lat = db.Column(db.Float)
    delivery_lng = db.Column(db.Float)
    status = db.Column(db.String(20), default=SaleStatus.CREATED, nullable=False, index=True)
    contract_no = db.Column(db.String(40))
    contract_hash = db.Column(db.String(64))
    contract_signature = db.Column(db.Text)
    payment_due_at = db.Column(db.DateTime)
    cancel_reason = db.Column(db.String(255))
    cancelled_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    settled_at = db.Column(db.DateTime)

    auction = db.relationship("Auction", backref=db.backref("sale_order", uselist=False))
    lot = db.relationship("ProduceLot")
    seal = db.relationship("Seal")
    farmer = db.relationship("Farmer")
    buyer = db.relationship("Buyer")
    apmc = db.relationship("Apmc")
    commodity = db.relationship("Commodity")
    history = db.relationship("SaleStatusHistory", backref="order", lazy="dynamic", order_by="SaleStatusHistory.id")

    @property
    def payment(self):
        from app.models.payment import Payment

        return Payment.query.filter_by(order_id=self.id).order_by(Payment.id.desc()).first()

    @property
    def shipment(self):
        from app.models.shipment import Shipment

        return Shipment.query.filter(Shipment.order_id == self.id, Shipment.status != "CANCELLED").order_by(
            Shipment.id.desc()).first()


class SaleStatusHistory(db.Model):
    __tablename__ = "sale_status_history"
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("sale_orders.id"), nullable=False, index=True)
    from_status = db.Column(db.String(20))
    to_status = db.Column(db.String(20), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    note = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, nullable=False)
    actor = db.relationship("User")


class SaleAmendment(TimestampMixin, db.Model):
    __tablename__ = "sale_amendments"
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("sale_orders.id"), nullable=False, index=True)
    field = db.Column(db.String(40), nullable=False)  # quantity | unit_price | delivery_address | CANCEL
    old_value = db.Column(db.String(255))
    new_value = db.Column(db.String(255))
    reason = db.Column(db.String(255), nullable=False)
    requested_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    status = db.Column(db.String(10), default="PENDING")  # PENDING APPROVED REJECTED
    decided_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    decided_at = db.Column(db.DateTime)
    decision_note = db.Column(db.String(255))

    order = db.relationship("SaleOrder", backref=db.backref("amendments", lazy="dynamic"))
    requested_by = db.relationship("User", foreign_keys=[requested_by_id])


class Invoice(db.Model):
    __tablename__ = "invoices"
    id = db.Column(db.Integer, primary_key=True)
    invoice_no = db.Column(db.String(40), unique=True, nullable=False)
    order_id = db.Column(db.Integer, db.ForeignKey("sale_orders.id"), nullable=False, index=True)
    invoice_type = db.Column(db.String(16), nullable=False)  # TAX_INVOICE | FARMER_BILL | FEE_RECEIPT | PAYMENT_RECEIPT
    party_type = db.Column(db.String(12))
    party_id = db.Column(db.Integer)
    amount = db.Column(Money, nullable=False)
    lines = db.Column(db.JSON)
    checksum = db.Column(db.String(64))
    issued_at = db.Column(db.DateTime, nullable=False)
    cancelled = db.Column(db.Boolean, default=False)

    order = db.relationship("SaleOrder", backref=db.backref("invoices", lazy="dynamic"))

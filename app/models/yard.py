"""Yard Trade - commission agents, yard locations, inward gate passes, yard lots and custody history.

A parallel domain to the e-Seal flow: it reuses Farmer, Commodity, Variety, Grade, MarketYard, Gate and Vehicle
but never touches ProduceLot / Seal / Auction / SaleOrder. All quantities are stored in quintals (QTL).
"""
from datetime import date

from app.extensions import db
from app.models.base import Quantity, SerializeMixin, TimestampMixin


class AgentStatus:
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    SUSPENDED = "SUSPENDED"
    REJECTED = "REJECTED"
    ALL = [PENDING, APPROVED, SUSPENDED, REJECTED]


class InwardStatus:
    REGISTERED = "REGISTERED"
    ALLOCATED = "ALLOCATED"
    RECEIVED = "RECEIVED"
    CANCELLED = "CANCELLED"
    ALL = [REGISTERED, ALLOCATED, RECEIVED, CANCELLED]


class YardLotStatus:
    AVAILABLE = "AVAILABLE"
    CLOSED = "CLOSED"  # nothing left physically in the yard and nothing unsold
    CANCELLED = "CANCELLED"
    ALL = [AVAILABLE, CLOSED, CANCELLED]


class CommissionAgent(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "commission_agents"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=True)
    agent_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    business_name = db.Column(db.String(150), nullable=False, index=True)
    contact_name = db.Column(db.String(120), nullable=False)
    mobile = db.Column(db.String(15))
    email = db.Column(db.String(120))
    address = db.Column(db.String(255))
    licence_no = db.Column(db.String(40), index=True)
    licence_valid_from = db.Column(db.Date)
    licence_valid_to = db.Column(db.Date)
    status = db.Column(db.String(12), default=AgentStatus.PENDING, nullable=False, index=True)
    status_reason = db.Column(db.String(255))
    approved_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_at = db.Column(db.DateTime)

    user = db.relationship("User", foreign_keys=[user_id])
    apmc = db.relationship("Apmc")
    locations = db.relationship("AgentLocation", backref="agent", lazy="dynamic")

    # `full_name` lets generic templates treat an agent like the other parties
    @property
    def full_name(self):
        return self.business_name

    def licence_valid(self, on=None):
        on = on or date.today()
        return bool(self.licence_valid_to and self.licence_valid_to >= on and
                    (self.licence_valid_from is None or self.licence_valid_from <= on))

    @property
    def eligible(self):
        """Licence + registration status only. Financial eligibility is added by the solvency service."""
        return self.status == AgentStatus.APPROVED and self.licence_valid()

    def authorized_locations(self, on=None):
        on = on or date.today()
        return [al.location for al in self.locations
                if al.valid_from <= on and (al.valid_to is None or al.valid_to >= on) and al.location.active]

    def __str__(self):
        return f"{self.business_name} ({self.agent_code})"


class YardLocation(TimestampMixin, db.Model):
    __tablename__ = "yard_locations"
    id = db.Column(db.Integer, primary_key=True)
    yard_id = db.Column(db.Integer, db.ForeignKey("market_yards.id"), nullable=False, index=True)
    code = db.Column(db.String(20), nullable=False)
    name = db.Column(db.String(80), nullable=False)
    location_type = db.Column(db.String(16), default="SHED")  # SHED PLATFORM GODOWN OPEN_YARD
    capacity_qty = db.Column(Quantity)
    active = db.Column(db.Boolean, default=True, nullable=False)
    __table_args__ = (db.UniqueConstraint("yard_id", "code", name="uq_yard_location_code"),)

    yard = db.relationship("MarketYard")

    @property
    def label(self):
        return f"{self.code} · {self.name}"

    def __str__(self):
        return self.label


class AgentLocation(TimestampMixin, db.Model):
    """Authorisation of an agent to hold stock at a yard location, effective-dated."""

    __tablename__ = "agent_locations"
    id = db.Column(db.Integer, primary_key=True)
    agent_id = db.Column(db.Integer, db.ForeignKey("commission_agents.id"), nullable=False, index=True)
    location_id = db.Column(db.Integer, db.ForeignKey("yard_locations.id"), nullable=False, index=True)
    valid_from = db.Column(db.Date, nullable=False, default=date.today)
    valid_to = db.Column(db.Date)
    __table_args__ = (db.UniqueConstraint("agent_id", "location_id", "valid_from", name="uq_agent_location"),)

    location = db.relationship("YardLocation")


class InwardGatePass(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "inward_gate_passes"
    id = db.Column(db.Integer, primary_key=True)
    pass_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    gate_id = db.Column(db.Integer, db.ForeignKey("gates.id"))
    vehicle_reg_no = db.Column(db.String(20), nullable=False, index=True)
    vehicle_type = db.Column(db.String(20))
    vehicle_id = db.Column(db.Integer, db.ForeignKey("vehicles.id"))
    driver_name = db.Column(db.String(120))
    driver_phone = db.Column(db.String(15))
    arrived_at = db.Column(db.DateTime, nullable=False, index=True)
    status = db.Column(db.String(12), default=InwardStatus.REGISTERED, nullable=False, index=True)
    remarks = db.Column(db.String(255))
    registered_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    received_at = db.Column(db.DateTime)
    received_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    cancel_reason = db.Column(db.String(255))

    apmc = db.relationship("Apmc")
    gate = db.relationship("Gate")
    registered_by = db.relationship("User", foreign_keys=[registered_by_id])
    received_by = db.relationship("User", foreign_keys=[received_by_id])
    items = db.relationship("InwardItem", backref="gate_pass", lazy="select", order_by="InwardItem.id")

    @property
    def total_bags(self):
        return sum(i.bags or 0 for i in self.items if i.status != InwardStatus.CANCELLED)

    @property
    def total_estimated_qty(self):
        return sum((i.estimated_qty for i in self.items if i.status != InwardStatus.CANCELLED), 0)

    def __str__(self):
        return self.pass_no


class InwardItem(TimestampMixin, SerializeMixin, db.Model):
    """One line per farmer x commodity (x variety) x commission agent on a gate pass."""

    __tablename__ = "inward_items"
    id = db.Column(db.Integer, primary_key=True)
    gate_pass_id = db.Column(db.Integer, db.ForeignKey("inward_gate_passes.id"), nullable=False, index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    commodity_id = db.Column(db.Integer, db.ForeignKey("commodities.id"), nullable=False, index=True)
    variety_id = db.Column(db.Integer, db.ForeignKey("varieties.id"))
    agent_id = db.Column(db.Integer, db.ForeignKey("commission_agents.id"), nullable=False, index=True)
    location_id = db.Column(db.Integer, db.ForeignKey("yard_locations.id"), index=True)
    bags = db.Column(db.Integer)
    bag_weight_kg = db.Column(db.Numeric(8, 3))
    estimated_qty = db.Column(Quantity, nullable=False)  # QTL; an ESTIMATE, never the verified weight
    unit = db.Column(db.String(8), default="QTL")
    status = db.Column(db.String(12), default=InwardStatus.REGISTERED, nullable=False, index=True)
    remarks = db.Column(db.String(255))
    __table_args__ = (
        db.UniqueConstraint("gate_pass_id", "farmer_id", "commodity_id", "variety_id", "agent_id",
                            name="uq_inward_item_line"),
        db.CheckConstraint("estimated_qty > 0", name="estimated_qty_positive"),
        db.CheckConstraint("bags IS NULL OR bags >= 0", name="bags_nonneg"),
    )

    farmer = db.relationship("Farmer")
    commodity = db.relationship("Commodity")
    variety = db.relationship("Variety")
    agent = db.relationship("CommissionAgent")
    location = db.relationship("YardLocation")


class YardLot(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "yard_lots"
    id = db.Column(db.Integer, primary_key=True)
    lot_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    inward_item_id = db.Column(db.Integer, db.ForeignKey("inward_items.id"), nullable=False, index=True)
    gate_pass_id = db.Column(db.Integer, db.ForeignKey("inward_gate_passes.id"), nullable=False, index=True)
    parent_lot_id = db.Column(db.Integer, db.ForeignKey("yard_lots.id"), index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    agent_id = db.Column(db.Integer, db.ForeignKey("commission_agents.id"), nullable=False, index=True)
    commodity_id = db.Column(db.Integer, db.ForeignKey("commodities.id"), nullable=False, index=True)
    variety_id = db.Column(db.Integer, db.ForeignKey("varieties.id"))
    grade_id = db.Column(db.Integer, db.ForeignKey("grades.id"))
    location_id = db.Column(db.Integer, db.ForeignKey("yard_locations.id"), index=True)
    bags = db.Column(db.Integer)
    # This lot's current share of the inward item. Sum over all lots of an item == item.estimated_qty.
    estimated_qty = db.Column(Quantity, nullable=False)
    verified_qty = db.Column(Quantity)
    unit = db.Column(db.String(8), default="QTL")
    status = db.Column(db.String(12), default=YardLotStatus.AVAILABLE, nullable=False, index=True)
    remarks = db.Column(db.String(255))
    __table_args__ = (db.CheckConstraint("estimated_qty >= 0", name="estimated_qty_nonneg"),)

    apmc = db.relationship("Apmc")
    inward_item = db.relationship("InwardItem", backref=db.backref("lots", lazy="select"))
    gate_pass = db.relationship("InwardGatePass")
    parent = db.relationship("YardLot", remote_side=[id], backref=db.backref("children", lazy="select"))
    farmer = db.relationship("Farmer")
    agent = db.relationship("CommissionAgent")
    commodity = db.relationship("Commodity")
    variety = db.relationship("Variety")
    grade = db.relationship("Grade")
    location = db.relationship("YardLocation")
    balance = db.relationship("InventoryBalance", uselist=False, backref="lot")
    custody = db.relationship("CustodyHistory", backref="lot", lazy="dynamic", order_by="CustodyHistory.id")

    @property
    def available_qty(self):
        return self.balance.unsold if self.balance else 0

    @property
    def reserved_qty(self):
        return self.balance.reserved if self.balance else 0

    @property
    def sold_qty(self):
        b = self.balance
        return (b.sold_pending_weighment + b.sold_pending_dispatch + b.dispatched) if b else 0

    @property
    def physical_qty(self):
        return self.balance.physical if self.balance else 0

    @property
    def days_in_storage(self):
        from app.utils.helpers import utcnow

        end = utcnow()
        return max(0, (end.date() - self.created_at.date()).days) if self.created_at else 0

    def __str__(self):
        return self.lot_no


class CustodyHistory(db.Model):
    """Who held a lot and where it was stored, over time."""

    __tablename__ = "custody_history"
    id = db.Column(db.Integer, primary_key=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("yard_lots.id"), nullable=False, index=True)
    event = db.Column(db.String(20), nullable=False)  # INWARD ALLOCATE TRANSFER_LOCATION TRANSFER_AGENT SPLIT
    from_agent_id = db.Column(db.Integer, db.ForeignKey("commission_agents.id"))
    to_agent_id = db.Column(db.Integer, db.ForeignKey("commission_agents.id"))
    from_location_id = db.Column(db.Integer, db.ForeignKey("yard_locations.id"))
    to_location_id = db.Column(db.Integer, db.ForeignKey("yard_locations.id"))
    reason = db.Column(db.String(255))
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, nullable=False)

    from_agent = db.relationship("CommissionAgent", foreign_keys=[from_agent_id])
    to_agent = db.relationship("CommissionAgent", foreign_keys=[to_agent_id])
    from_location = db.relationship("YardLocation", foreign_keys=[from_location_id])
    to_location = db.relationship("YardLocation", foreign_keys=[to_location_id])
    user = db.relationship("User")

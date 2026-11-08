"""Module 6 - APMC Administration."""
from app.extensions import db
from app.models.base import Money, Percent, SerializeMixin, TimestampMixin


class Apmc(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "apmcs"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(12), unique=True, nullable=False)
    name = db.Column(db.String(150), nullable=False)
    district = db.Column(db.String(80))
    state = db.Column(db.String(80))
    address = db.Column(db.String(255))
    phone = db.Column(db.String(20))
    email = db.Column(db.String(120))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    licence_no = db.Column(db.String(40))
    active = db.Column(db.Boolean, default=True)

    yards = db.relationship("MarketYard", backref="apmc", lazy="dynamic")
    warehouses = db.relationship("Warehouse", backref="apmc", lazy="dynamic")
    departments = db.relationship("Department", backref="apmc", lazy="dynamic")

    def __str__(self):
        return f"{self.name} ({self.code})"


class MarketYard(TimestampMixin, db.Model):
    __tablename__ = "market_yards"
    id = db.Column(db.Integer, primary_key=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    code = db.Column(db.String(20), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    address = db.Column(db.String(255))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    active = db.Column(db.Boolean, default=True)
    gates = db.relationship("Gate", backref="yard", lazy="dynamic")
    __table_args__ = (db.UniqueConstraint("apmc_id", "code", name="uq_yard_code"),)


class Gate(db.Model):
    __tablename__ = "gates"
    id = db.Column(db.Integer, primary_key=True)
    yard_id = db.Column(db.Integer, db.ForeignKey("market_yards.id"), nullable=False)
    code = db.Column(db.String(20), nullable=False)
    name = db.Column(db.String(80), nullable=False)
    gate_type = db.Column(db.String(10), default="BOTH")  # IN | OUT | BOTH
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    active = db.Column(db.Boolean, default=True)


class Warehouse(TimestampMixin, db.Model):
    __tablename__ = "warehouses"
    id = db.Column(db.Integer, primary_key=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    code = db.Column(db.String(20))
    name = db.Column(db.String(120), nullable=False)
    operator = db.Column(db.String(120))
    capacity_mt = db.Column(db.Numeric(12, 2))
    address = db.Column(db.String(255))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    wdra_reg_no = db.Column(db.String(40))
    active = db.Column(db.Boolean, default=True)


class Department(db.Model):
    __tablename__ = "departments"
    id = db.Column(db.Integer, primary_key=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False)
    name = db.Column(db.String(80), nullable=False)
    head_user_id = db.Column(db.Integer, db.ForeignKey("users.id", use_alter=True))


class SourceLocation(TimestampMixin, db.Model):
    """Farm, warehouse, FPO centre or storage where produce may be sealed (requires APMC authorization)."""

    __tablename__ = "source_locations"
    id = db.Column(db.Integer, primary_key=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=True, index=True)
    location_type = db.Column(db.String(12), nullable=False)  # FARM WAREHOUSE FPO STORAGE COLLECTION
    name = db.Column(db.String(150), nullable=False)
    address = db.Column(db.String(255))
    village = db.Column(db.String(80))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    landholding_id = db.Column(db.Integer, db.ForeignKey("landholdings.id"))
    warehouse_id = db.Column(db.Integer, db.ForeignKey("warehouses.id"))
    status = db.Column(db.String(12), default="PENDING")  # PENDING APPROVED REJECTED SUSPENDED
    approved_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_at = db.Column(db.DateTime)
    remarks = db.Column(db.String(255))

    apmc = db.relationship("Apmc")
    farmer = db.relationship("Farmer", backref=db.backref("source_locations", lazy="dynamic"))


class FeeConfig(TimestampMixin, db.Model):
    """Market fee & statutory charges, effective-dated, per APMC and optionally per commodity."""

    __tablename__ = "fee_configs"
    id = db.Column(db.Integer, primary_key=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    commodity_id = db.Column(db.Integer, db.ForeignKey("commodities.id"), nullable=True)
    market_fee_pct = db.Column(Percent, nullable=False, default=1.0)  # paid by buyer
    supervision_cess_pct = db.Column(Percent, nullable=False, default=0.05)  # statutory, buyer
    farmer_deduction_pct = db.Column(Percent, nullable=False, default=0.0)  # e.g. commission (normally 0)
    handling_per_unit = db.Column(Money, nullable=False, default=0)  # hamali per quintal, farmer
    weighing_per_unit = db.Column(Money, nullable=False, default=0)  # tolai per quintal, farmer
    transport_rate_per_km_unit = db.Column(Money, nullable=False, default=0)  # per qtl per km, buyer
    gst_pct_on_fee = db.Column(Percent, nullable=False, default=0.0)
    effective_from = db.Column(db.Date, nullable=False)
    effective_to = db.Column(db.Date)
    active = db.Column(db.Boolean, default=True)

    apmc = db.relationship("Apmc")
    commodity = db.relationship("Commodity")


class MarketSetting(db.Model):
    __tablename__ = "market_settings"
    id = db.Column(db.Integer, primary_key=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False)
    commodity_id = db.Column(db.Integer, db.ForeignKey("commodities.id"), nullable=True)
    min_increment = db.Column(Money, default=10)
    auction_duration_minutes = db.Column(db.Integer, default=60)
    anti_snipe_seconds = db.Column(db.Integer, default=60)
    farmer_accept_hours = db.Column(db.Integer, default=24)
    quantity_tolerance_pct = db.Column(Percent, default=1.0)
    min_deposit_pct = db.Column(Percent, default=5.0)  # buyer deposit vs. bid value
    trading_open = db.Column(db.Boolean, default=True)
    __table_args__ = (db.UniqueConstraint("apmc_id", "commodity_id", name="uq_market_setting"),)

    commodity = db.relationship("Commodity")


class ApprovalRule(db.Model):
    """Configurable approval workflow: which role must approve which lifecycle stage."""

    __tablename__ = "approval_rules"
    id = db.Column(db.Integer, primary_key=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False)
    stage = db.Column(db.String(40), nullable=False)
    required_role = db.Column(db.String(20), nullable=False)
    enabled = db.Column(db.Boolean, default=True)
    auto_approve = db.Column(db.Boolean, default=False)
    description = db.Column(db.String(255))
    __table_args__ = (db.UniqueConstraint("apmc_id", "stage", name="uq_approval_stage"),)


class InspectionSchedule(TimestampMixin, db.Model):
    __tablename__ = "inspection_schedules"
    id = db.Column(db.Integer, primary_key=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("produce_lots.id"), nullable=False, index=True)
    inspector_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    scheduled_at = db.Column(db.DateTime, nullable=False)
    mode = db.Column(db.String(10), default="PHYSICAL")  # PHYSICAL | REMOTE
    status = db.Column(db.String(12), default="SCHEDULED")  # SCHEDULED DONE CANCELLED MISSED
    scheduled_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    notes = db.Column(db.String(255))

    lot = db.relationship("ProduceLot", backref=db.backref("schedules", lazy="dynamic"))
    inspector = db.relationship("User", foreign_keys=[inspector_id])

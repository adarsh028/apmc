"""Module 7 - Produce lot registration."""
from app.extensions import db
from app.models.base import Quantity, SerializeMixin, TimestampMixin


class LotStatus:
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    VERIFIED = "VERIFIED"  # APMC verified farmer/ownership/source
    INSPECTION_SCHEDULED = "INSPECTION_SCHEDULED"
    INSPECTED = "INSPECTED"
    SEALED = "SEALED"
    LISTED = "LISTED"
    SOLD = "SOLD"
    DISPATCHED = "DISPATCHED"
    DELIVERED = "DELIVERED"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"
    ALL = [DRAFT, SUBMITTED, VERIFIED, INSPECTION_SCHEDULED, INSPECTED, SEALED, LISTED, SOLD,
           DISPATCHED, DELIVERED, COMPLETED, REJECTED, WITHDRAWN]


class ProduceLot(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "produce_lots"
    id = db.Column(db.Integer, primary_key=True)
    lot_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    commodity_id = db.Column(db.Integer, db.ForeignKey("commodities.id"), nullable=False, index=True)
    variety_id = db.Column(db.Integer, db.ForeignKey("varieties.id"))
    declared_qty = db.Column(Quantity, nullable=False)
    unit = db.Column(db.String(8), default="QTL")
    bags_count = db.Column(db.Integer)
    packaging_type = db.Column(db.String(30))  # JUTE_BAG PP_BAG CRATE LOOSE BOX
    harvest_date = db.Column(db.Date)
    expected_sale_date = db.Column(db.Date)
    expected_arrival_date = db.Column(db.Date)
    actual_arrival_date = db.Column(db.Date)
    source_location_id = db.Column(db.Integer, db.ForeignKey("source_locations.id"))
    landholding_id = db.Column(db.Integer, db.ForeignKey("landholdings.id"))
    source_lat = db.Column(db.Float)
    source_lng = db.Column(db.Float)
    source_address = db.Column(db.String(255))
    storage_condition = db.Column(db.String(60))
    expected_price = db.Column(db.Numeric(12, 2))
    farmer_notes = db.Column(db.Text)

    status = db.Column(db.String(24), default=LotStatus.DRAFT, nullable=False, index=True)
    rejection_reason = db.Column(db.String(255))
    resubmission_count = db.Column(db.Integer, default=0)
    submitted_at = db.Column(db.DateTime)
    verified_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    verified_at = db.Column(db.DateTime)
    verification_checklist = db.Column(db.JSON)

    # results of inspection (denormalised for fast listing)
    net_qty = db.Column(Quantity)
    grade_id = db.Column(db.Integer, db.ForeignKey("grades.id"))
    sold_qty = db.Column(Quantity)

    farmer = db.relationship("Farmer", backref=db.backref("lots", lazy="dynamic"))
    apmc = db.relationship("Apmc")
    commodity = db.relationship("Commodity")
    variety = db.relationship("Variety")
    grade = db.relationship("Grade")
    source_location = db.relationship("SourceLocation")
    landholding = db.relationship("Landholding")
    verified_by = db.relationship("User", foreign_keys=[verified_by_id])
    history = db.relationship("LotStatusHistory", backref="lot", lazy="dynamic",
                              order_by="LotStatusHistory.id")

    @property
    def quantity(self):
        return self.net_qty if self.net_qty is not None else self.declared_qty

    @property
    def active_seal(self):
        from app.models.seal import Seal

        return (Seal.query.filter(Seal.lot_id == self.id, Seal.status.notin_(["REVOKED"]))
                .order_by(Seal.id.desc()).first())

    @property
    def latest_inspection(self):
        from app.models.quality import Inspection

        return Inspection.query.filter_by(lot_id=self.id).order_by(Inspection.id.desc()).first()

    def __str__(self):
        return self.lot_no


class LotStatusHistory(db.Model):
    __tablename__ = "lot_status_history"
    id = db.Column(db.Integer, primary_key=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("produce_lots.id"), nullable=False, index=True)
    from_status = db.Column(db.String(24))
    to_status = db.Column(db.String(24), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    note = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, nullable=False)
    actor = db.relationship("User")

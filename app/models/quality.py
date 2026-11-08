"""Module 8 - Weighment and Quality Inspection."""
from app.extensions import db
from app.models.base import Quantity, SerializeMixin, TimestampMixin


class Inspection(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "inspections"
    id = db.Column(db.Integer, primary_key=True)
    report_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("produce_lots.id"), nullable=False, index=True)
    inspector_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    schedule_id = db.Column(db.Integer, db.ForeignKey("inspection_schedules.id"))
    is_retest = db.Column(db.Boolean, default=False)
    parent_inspection_id = db.Column(db.Integer, db.ForeignKey("inspections.id"))

    inspected_at = db.Column(db.DateTime)
    gross_weight = db.Column(Quantity)
    tare_weight = db.Column(Quantity)
    net_weight = db.Column(Quantity)
    weight_unit = db.Column(db.String(8), default="QTL")
    weight_source = db.Column(db.String(12), default="MANUAL")  # MANUAL | WEIGHBRIDGE
    weighbridge_ticket_id = db.Column(db.Integer, db.ForeignKey("weighbridge_tickets.id"))
    bags_count = db.Column(db.Integer)
    packaging_type = db.Column(db.String(30))
    storage_condition = db.Column(db.String(60))
    variety_verified = db.Column(db.Boolean, default=True)

    computed_grade_id = db.Column(db.Integer, db.ForeignKey("grades.id"))
    final_grade_id = db.Column(db.Integer, db.ForeignKey("grades.id"))
    grade_override_reason = db.Column(db.String(255))
    result = db.Column(db.String(10))  # PASS | FAIL
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    location_label = db.Column(db.String(150))
    remarks = db.Column(db.Text)

    status = db.Column(db.String(12), default="DRAFT", index=True)  # DRAFT SUBMITTED APPROVED REJECTED
    submitted_at = db.Column(db.DateTime)
    inspector_signature = db.Column(db.Text)  # Ed25519 signature over report payload
    report_hash = db.Column(db.String(64))
    approved_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_at = db.Column(db.DateTime)
    rejection_reason = db.Column(db.String(255))
    certificate_no = db.Column(db.String(40))

    lot = db.relationship("ProduceLot", backref=db.backref("inspections", lazy="dynamic"))
    inspector = db.relationship("User", foreign_keys=[inspector_id])
    approved_by = db.relationship("User", foreign_keys=[approved_by_id])
    computed_grade = db.relationship("Grade", foreign_keys=[computed_grade_id])
    final_grade = db.relationship("Grade", foreign_keys=[final_grade_id])
    readings = db.relationship("InspectionReading", backref="inspection", lazy="joined",
                               cascade="all, delete-orphan")
    weighbridge_ticket = db.relationship("WeighbridgeTicket")

    def reading(self, code):
        for r in self.readings:
            if r.parameter and r.parameter.code == code:
                return r.value
        return None


class InspectionReading(db.Model):
    __tablename__ = "inspection_readings"
    id = db.Column(db.Integer, primary_key=True)
    inspection_id = db.Column(db.Integer, db.ForeignKey("inspections.id"), nullable=False, index=True)
    parameter_id = db.Column(db.Integer, db.ForeignKey("quality_parameters.id"), nullable=False)
    value = db.Column(db.Float, nullable=False)
    source = db.Column(db.String(10), default="FIELD")  # FIELD | LAB
    parameter = db.relationship("QualityParameter", lazy="joined")


class WeighbridgeTicket(db.Model):
    """Reading posted by a (simulated) weighbridge device."""

    __tablename__ = "weighbridge_tickets"
    id = db.Column(db.Integer, primary_key=True)
    ticket_no = db.Column(db.String(40), unique=True, nullable=False)
    device_id = db.Column(db.String(40), nullable=False)
    lot_id = db.Column(db.Integer, db.ForeignKey("produce_lots.id"), index=True)
    vehicle_reg_no = db.Column(db.String(15))
    gross_kg = db.Column(db.Numeric(12, 2), nullable=False)
    tare_kg = db.Column(db.Numeric(12, 2), nullable=False)
    net_kg = db.Column(db.Numeric(12, 2), nullable=False)
    captured_at = db.Column(db.DateTime, nullable=False)
    signature = db.Column(db.String(128))
    used = db.Column(db.Boolean, default=False)


class LabTest(TimestampMixin, db.Model):
    __tablename__ = "lab_tests"
    id = db.Column(db.Integer, primary_key=True)
    lab_ref = db.Column(db.String(40), unique=True, nullable=False)
    inspection_id = db.Column(db.Integer, db.ForeignKey("inspections.id"), nullable=False, index=True)
    requested_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    lab_name = db.Column(db.String(120), default="APMC Quality Lab")
    parameters = db.Column(db.JSON)  # list of parameter codes
    sample_id = db.Column(db.String(40))
    status = db.Column(db.String(12), default="REQUESTED")  # REQUESTED SAMPLE_RECEIVED COMPLETED CANCELLED
    results = db.Column(db.JSON)  # {code: value}
    completed_at = db.Column(db.DateTime)
    certificate_hash = db.Column(db.String(64))
    remarks = db.Column(db.String(255))

    inspection = db.relationship("Inspection", backref=db.backref("lab_tests", lazy="dynamic"))
    requested_by = db.relationship("User")


class QualityAppeal(TimestampMixin, db.Model):
    __tablename__ = "quality_appeals"
    id = db.Column(db.Integer, primary_key=True)
    inspection_id = db.Column(db.Integer, db.ForeignKey("inspections.id"), nullable=False, index=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("produce_lots.id"), nullable=False, index=True)
    raised_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    kind = db.Column(db.String(8), nullable=False)  # RETEST | APPEAL
    reason = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(12), default="OPEN")  # OPEN ACCEPTED REJECTED CLOSED
    decision = db.Column(db.Text)
    decided_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    decided_at = db.Column(db.DateTime)
    new_inspection_id = db.Column(db.Integer, db.ForeignKey("inspections.id"))

    inspection = db.relationship("Inspection", foreign_keys=[inspection_id])
    lot = db.relationship("ProduceLot")
    raised_by = db.relationship("User", foreign_keys=[raised_by_id])

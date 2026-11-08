"""Module 5 - Transporter and Driver Management."""
from datetime import date

from app.extensions import db
from app.models.base import SerializeMixin, TimestampMixin


class Transporter(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "transporters"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=True)
    code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    name = db.Column(db.String(150), nullable=False)
    contact_name = db.Column(db.String(120))
    mobile = db.Column(db.String(15))
    email = db.Column(db.String(120))
    address = db.Column(db.String(255))
    gstin = db.Column(db.String(15))
    pan_masked = db.Column(db.String(12))
    status = db.Column(db.String(12), default="PENDING", index=True)  # PENDING APPROVED SUSPENDED REJECTED
    status_reason = db.Column(db.String(255))
    approved_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_at = db.Column(db.DateTime)
    rating = db.Column(db.Float, default=5.0)
    trips_completed = db.Column(db.Integer, default=0)
    on_time_trips = db.Column(db.Integer, default=0)

    user = db.relationship("User", foreign_keys=[user_id])
    apmc = db.relationship("Apmc")
    drivers = db.relationship("Driver", backref="transporter", lazy="dynamic")
    vehicles = db.relationship("Vehicle", backref="transporter", lazy="dynamic")

    @property
    def on_time_pct(self):
        return round(100.0 * self.on_time_trips / self.trips_completed, 1) if self.trips_completed else None

    def __str__(self):
        return f"{self.name} ({self.code})"


class Driver(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "drivers"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=True)
    transporter_id = db.Column(db.Integer, db.ForeignKey("transporters.id"), nullable=False, index=True)
    code = db.Column(db.String(32), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    mobile = db.Column(db.String(15))
    dob = db.Column(db.Date)
    uid_masked = db.Column(db.String(20))
    dl_number = db.Column(db.String(20), nullable=False)
    dl_class = db.Column(db.String(20))
    dl_valid_to = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(12), default="PENDING", index=True)  # PENDING APPROVED SUSPENDED REJECTED
    available = db.Column(db.Boolean, default=True)
    current_status = db.Column(db.String(20), default="OFF_DUTY")  # OFF_DUTY AVAILABLE ON_TRIP BREAK
    rating = db.Column(db.Float, default=5.0)

    user = db.relationship("User", foreign_keys=[user_id])

    def documents_valid(self, on=None):
        on = on or date.today()
        return bool(self.dl_valid_to and self.dl_valid_to >= on)

    def __str__(self):
        return f"{self.name} ({self.code})"


class Vehicle(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "vehicles"
    id = db.Column(db.Integer, primary_key=True)
    transporter_id = db.Column(db.Integer, db.ForeignKey("transporters.id"), nullable=False, index=True)
    reg_no = db.Column(db.String(15), unique=True, nullable=False, index=True)
    vehicle_type = db.Column(db.String(20), nullable=False)  # PICKUP TEMPO TRUCK TRAILER REEFER
    capacity_kg = db.Column(db.Integer, nullable=False)
    rc_valid_to = db.Column(db.Date)
    insurance_policy_no = db.Column(db.String(40))
    insurance_valid_to = db.Column(db.Date, nullable=False)
    fitness_valid_to = db.Column(db.Date, nullable=False)
    permit_type = db.Column(db.String(20))  # STATE NATIONAL
    permit_valid_to = db.Column(db.Date, nullable=False)
    puc_valid_to = db.Column(db.Date)
    gps_device_id = db.Column(db.String(40))
    status = db.Column(db.String(12), default="PENDING", index=True)  # PENDING APPROVED SUSPENDED REJECTED
    available = db.Column(db.Boolean, default=True)

    def document_issues(self, on=None):
        on = on or date.today()
        issues = []
        for label, d in (("Insurance", self.insurance_valid_to), ("Fitness", self.fitness_valid_to),
                         ("Permit", self.permit_valid_to), ("RC", self.rc_valid_to)):
            if label == "RC" and d is None:
                continue
            if d is None or d < on:
                issues.append(f"{label} expired" if d else f"{label} missing")
        return issues

    def documents_valid(self, on=None):
        return not self.document_issues(on)

    def __str__(self):
        return f"{self.reg_no} ({self.vehicle_type}, {self.capacity_kg} kg)"


class AvailabilitySlot(db.Model):
    __tablename__ = "availability_slots"
    id = db.Column(db.Integer, primary_key=True)
    entity_type = db.Column(db.String(10), nullable=False)  # driver | vehicle
    entity_id = db.Column(db.Integer, nullable=False, index=True)
    day = db.Column(db.Date, nullable=False)
    available = db.Column(db.Boolean, default=True)
    note = db.Column(db.String(120))
    __table_args__ = (db.UniqueConstraint("entity_type", "entity_id", "day", name="uq_availability"),)

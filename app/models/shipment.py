"""Modules 13-16 - Transport assignment, dispatch, tracking and delivery."""
from app.extensions import db
from app.models.base import Money, Quantity, SerializeMixin, TimestampMixin


class ShipmentStatus:
    ASSIGNED = "ASSIGNED"
    CONFIRMED = "CONFIRMED"
    PICKUP_VERIFIED = "PICKUP_VERIFIED"
    DISPATCHED = "DISPATCHED"
    IN_TRANSIT = "IN_TRANSIT"
    DELIVERED = "DELIVERED"
    CLOSED = "CLOSED"
    CANCELLED = "CANCELLED"
    ACTIVE = [ASSIGNED, CONFIRMED, PICKUP_VERIFIED, DISPATCHED, IN_TRANSIT]
    ALL = [ASSIGNED, CONFIRMED, PICKUP_VERIFIED, DISPATCHED, IN_TRANSIT, DELIVERED, CLOSED, CANCELLED]


class Shipment(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "shipments"
    __serialize_exclude__ = ("gate_pass_token",)

    id = db.Column(db.Integer, primary_key=True)
    shipment_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    order_id = db.Column(db.Integer, db.ForeignKey("sale_orders.id"), nullable=False, index=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("produce_lots.id"), nullable=False, index=True)
    seal_id = db.Column(db.Integer, db.ForeignKey("seals.id"), nullable=False, index=True)
    transporter_id = db.Column(db.Integer, db.ForeignKey("transporters.id"), nullable=False, index=True)
    driver_id = db.Column(db.Integer, db.ForeignKey("drivers.id"), nullable=False, index=True)
    vehicle_id = db.Column(db.Integer, db.ForeignKey("vehicles.id"), nullable=False, index=True)
    load_kg = db.Column(db.Numeric(12, 2), nullable=False)
    origin_label = db.Column(db.String(200))
    origin_lat = db.Column(db.Float)
    origin_lng = db.Column(db.Float)
    destination_label = db.Column(db.String(200))
    dest_lat = db.Column(db.Float)
    dest_lng = db.Column(db.Float)
    route_waypoints = db.Column(db.JSON)  # [[lat,lng], ...] planned corridor incl. origin/destination
    distance_km = db.Column(db.Float)
    planned_dispatch_at = db.Column(db.DateTime)
    expected_delivery_at = db.Column(db.DateTime)
    eta_at = db.Column(db.DateTime)
    transport_charge = db.Column(Money, default=0)
    gate_id = db.Column(db.Integer, db.ForeignKey("gates.id"))
    gate_pass_no = db.Column(db.String(40), unique=True)
    gate_pass_token = db.Column(db.String(64))
    gate_pass_valid_until = db.Column(db.DateTime)
    status = db.Column(db.String(16), default=ShipmentStatus.ASSIGNED, nullable=False, index=True)
    assigned_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    confirmed_at = db.Column(db.DateTime)
    pickup_verified_at = db.Column(db.DateTime)
    dispatched_at = db.Column(db.DateTime)
    dispatch_authorized_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    dispatch_lat = db.Column(db.Float)
    dispatch_lng = db.Column(db.Float)
    delivered_at = db.Column(db.DateTime)
    closed_at = db.Column(db.DateTime)
    is_delayed = db.Column(db.Boolean, default=False)
    deviation_count = db.Column(db.Integer, default=0)
    last_lat = db.Column(db.Float)
    last_lng = db.Column(db.Float)
    last_ping_at = db.Column(db.DateTime)
    cancel_reason = db.Column(db.String(255))

    order = db.relationship("SaleOrder")
    lot = db.relationship("ProduceLot")
    seal = db.relationship("Seal")
    transporter = db.relationship("Transporter")
    driver = db.relationship("Driver")
    vehicle = db.relationship("Vehicle")
    gate = db.relationship("Gate")
    dispatch_authorized_by = db.relationship("User", foreign_keys=[dispatch_authorized_by_id])
    assigned_by = db.relationship("User", foreign_keys=[assigned_by_id])
    points = db.relationship("TrackingPoint", backref="shipment", lazy="dynamic", order_by="TrackingPoint.id")
    events = db.relationship("ShipmentEvent", backref="shipment", lazy="dynamic", order_by="ShipmentEvent.id")

    @property
    def delivery(self):
        return Delivery.query.filter_by(shipment_id=self.id).order_by(Delivery.id.desc()).first()


class TrackingPoint(db.Model):
    __tablename__ = "tracking_points"
    id = db.Column(db.Integer, primary_key=True)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False, index=True)
    lat = db.Column(db.Float, nullable=False)
    lng = db.Column(db.Float, nullable=False)
    speed_kmph = db.Column(db.Float)
    accuracy_m = db.Column(db.Float)
    source = db.Column(db.String(10), default="DEVICE")  # BROWSER DEVICE SIMULATOR MANUAL
    deviation_km = db.Column(db.Float)
    remaining_km = db.Column(db.Float)
    recorded_at = db.Column(db.DateTime, nullable=False, index=True)


class ShipmentEvent(db.Model):
    __tablename__ = "shipment_events"
    id = db.Column(db.Integer, primary_key=True)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False, index=True)
    event_type = db.Column(db.String(24), nullable=False)
    # ASSIGNED CONFIRMED PICKUP_SCAN GATE_OUT CHECKPOINT DEVIATION DELAY STATUS DELIVERY_SCAN DELIVERED CLOSED
    description = db.Column(db.String(255))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    location_label = db.Column(db.String(150))
    validation = db.Column(db.String(20))
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, nullable=False)
    actor = db.relationship("User")


class Delivery(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "deliveries"
    __serialize_exclude__ = ("otp_hash",)

    id = db.Column(db.Integer, primary_key=True)
    pod_no = db.Column(db.String(40), unique=True, nullable=False)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False, index=True)
    order_id = db.Column(db.Integer, db.ForeignKey("sale_orders.id"), nullable=False, index=True)
    seal_scan_ok = db.Column(db.Boolean, default=False)
    receiver_name = db.Column(db.String(120))
    receiver_mobile = db.Column(db.String(15))
    receiver_id_masked = db.Column(db.String(20))
    otp_hash = db.Column(db.String(128))
    otp_expires_at = db.Column(db.DateTime)
    otp_attempts = db.Column(db.Integer, default=0)
    otp_verified = db.Column(db.Boolean, default=False)
    delivered_qty = db.Column(Quantity)
    quality_ok = db.Column(db.Boolean)
    quality_remarks = db.Column(db.String(255))
    signature_path = db.Column(db.String(255))
    photo_document_id = db.Column(db.Integer, db.ForeignKey("documents.id"))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    delivered_at = db.Column(db.DateTime)
    status = db.Column(db.String(12), default="PENDING", index=True)  # PENDING VERIFIED DISCREPANCY CLOSED
    discrepancy_type = db.Column(db.String(20))  # QUANTITY QUALITY DAMAGE SEAL WRONG_ITEM
    discrepancy_details = db.Column(db.Text)
    grievance_id = db.Column(db.Integer, db.ForeignKey("grievances.id"))
    pod_hash = db.Column(db.String(64))

    shipment = db.relationship("Shipment")
    order = db.relationship("SaleOrder")

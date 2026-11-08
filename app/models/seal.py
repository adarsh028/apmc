"""Module 9 - Digital Produce Seal Management."""
from app.extensions import db
from app.models.base import SerializeMixin, TimestampMixin


class SealStatus:
    GENERATED = "GENERATED"
    VERIFIED = "VERIFIED"
    ACTIVE = "ACTIVE"
    LISTED = "LISTED"
    AUCTIONED = "AUCTIONED"
    SOLD = "SOLD"
    PAYMENT_AUTHORIZED = "PAYMENT_AUTHORIZED"
    DISPATCHED = "DISPATCHED"
    IN_TRANSIT = "IN_TRANSIT"
    DELIVERED = "DELIVERED"
    COMPLETED = "COMPLETED"
    SUSPENDED = "SUSPENDED"
    REVOKED = "REVOKED"

    FLOW = [GENERATED, VERIFIED, ACTIVE, LISTED, AUCTIONED, SOLD, PAYMENT_AUTHORIZED,
            DISPATCHED, IN_TRANSIT, DELIVERED, COMPLETED]
    ALL = FLOW + [SUSPENDED, REVOKED]
    LABELS = {s: s.replace("_", " ").title() for s in ALL}


class Seal(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "seals"
    __serialize_exclude__ = ("payload_json",)

    id = db.Column(db.Integer, primary_key=True)
    seal_id = db.Column(db.String(40), unique=True, nullable=False, index=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("produce_lots.id"), nullable=False, index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    inspection_id = db.Column(db.Integer, db.ForeignKey("inspections.id"))
    encoding = db.Column(db.String(6), default="QR")  # QR UID RFID NFC
    uid_code = db.Column(db.String(24), unique=True, nullable=False)  # short human UID printed on label
    tag_id = db.Column(db.String(64), unique=True)  # RFID/NFC tag serial
    payload_json = db.Column(db.Text, nullable=False)  # canonical JSON that is hashed + signed
    payload_hash = db.Column(db.String(64), nullable=False, index=True)
    signature = db.Column(db.Text, nullable=False)
    key_id = db.Column(db.String(40), nullable=False)
    status = db.Column(db.String(20), default=SealStatus.GENERATED, nullable=False, index=True)
    status_before_suspension = db.Column(db.String(20))
    version = db.Column(db.Integer, default=1)
    previous_seal_id = db.Column(db.Integer, db.ForeignKey("seals.id"))
    revocation_reason = db.Column(db.String(255))
    issued_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    activated_at = db.Column(db.DateTime)
    labels_printed = db.Column(db.Integer, default=0)
    attached_at = db.Column(db.DateTime)
    attached_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    qr_path = db.Column(db.String(255))
    ledger_ref = db.Column(db.String(80))

    lot = db.relationship("ProduceLot", backref=db.backref("seals", lazy="dynamic"))
    farmer = db.relationship("Farmer")
    apmc = db.relationship("Apmc")
    inspection = db.relationship("Inspection")
    issued_by = db.relationship("User", foreign_keys=[issued_by_id])
    previous_seal = db.relationship("Seal", remote_side=[id], foreign_keys=[previous_seal_id])
    events = db.relationship("SealEvent", backref="seal", lazy="dynamic", order_by="SealEvent.id")
    scans = db.relationship("SealScan", backref="seal", lazy="dynamic", order_by="SealScan.id.desc()")

    @property
    def status_label(self):
        return SealStatus.LABELS.get(self.status, self.status)

    @property
    def flow_index(self):
        return SealStatus.FLOW.index(self.status) if self.status in SealStatus.FLOW else -1

    def __str__(self):
        return self.seal_id


class SealEvent(db.Model):
    __tablename__ = "seal_events"
    id = db.Column(db.Integer, primary_key=True)
    seal_id = db.Column(db.Integer, db.ForeignKey("seals.id"), nullable=False, index=True)
    event_type = db.Column(db.String(30), nullable=False)
    from_status = db.Column(db.String(20))
    to_status = db.Column(db.String(20))
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    actor_role = db.Column(db.String(20))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    location_label = db.Column(db.String(150))
    note = db.Column(db.String(255))
    meta = db.Column(db.JSON)
    validation = db.Column(db.String(20), default="OK")
    ledger_entry_id = db.Column(db.Integer, db.ForeignKey("ledger_entries.id"))
    created_at = db.Column(db.DateTime, nullable=False, index=True)

    actor = db.relationship("User")
    ledger_entry = db.relationship("LedgerEntry")


class SealScan(db.Model):
    __tablename__ = "seal_scans"
    id = db.Column(db.Integer, primary_key=True)
    seal_id = db.Column(db.Integer, db.ForeignKey("seals.id"), nullable=True, index=True)
    seal_code_presented = db.Column(db.String(64))
    scanned_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    scan_type = db.Column(db.String(12), nullable=False)  # VERIFY PUBLIC ATTACH PICKUP GATE CHECKPOINT DELIVERY
    method = db.Column(db.String(8), default="QR")  # QR UID RFID NFC MANUAL
    hash_presented = db.Column(db.String(64))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    location_label = db.Column(db.String(150))
    result = db.Column(db.String(12), nullable=False)  # VALID INVALID MISMATCH REVOKED SUSPENDED NOT_FOUND
    detail = db.Column(db.String(255))
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id", use_alter=True))
    ip = db.Column(db.String(45))
    created_at = db.Column(db.DateTime, nullable=False, index=True)

    scanned_by = db.relationship("User")

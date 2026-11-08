"""Module 3 - Farmer Management."""
from app.extensions import db
from app.models.base import SerializeMixin, TimestampMixin


class Farmer(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "farmers"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=True)
    farmer_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    apmc_reg_no = db.Column(db.String(40), unique=True)
    full_name = db.Column(db.String(120), nullable=False, index=True)
    father_or_spouse_name = db.Column(db.String(120))
    dob = db.Column(db.Date)
    gender = db.Column(db.String(10))
    category = db.Column(db.String(20))  # SMALL MARGINAL MEDIUM LARGE
    mobile = db.Column(db.String(15), index=True)
    email = db.Column(db.String(120))
    village = db.Column(db.String(80))
    taluka = db.Column(db.String(80))
    district = db.Column(db.String(80))
    state = db.Column(db.String(80))
    pincode = db.Column(db.String(10))
    fpo_name = db.Column(db.String(150))
    status = db.Column(db.String(12), default="PENDING", index=True)  # PENDING APPROVED REJECTED SUSPENDED
    status_reason = db.Column(db.String(255))
    farmer_grade = db.Column(db.String(2), default="B")  # A B C - reliability grade
    approved_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_at = db.Column(db.DateTime)

    user = db.relationship("User", foreign_keys=[user_id])
    apmc = db.relationship("Apmc")
    approved_by = db.relationship("User", foreign_keys=[approved_by_id])
    landholdings = db.relationship("Landholding", backref="farmer", lazy="dynamic")
    crops = db.relationship("CropRecord", backref="farmer", lazy="dynamic")

    @property
    def total_land_ha(self):
        return sum(float(lh.area_hectare or 0) for lh in self.landholdings)

    def __str__(self):
        return f"{self.full_name} ({self.farmer_code})"


class Landholding(TimestampMixin, db.Model):
    __tablename__ = "landholdings"
    id = db.Column(db.Integer, primary_key=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    survey_no = db.Column(db.String(40), nullable=False)
    khata_no = db.Column(db.String(40))
    village = db.Column(db.String(80))
    taluka = db.Column(db.String(80))
    district = db.Column(db.String(80))
    area_hectare = db.Column(db.Numeric(10, 3), nullable=False)
    ownership_type = db.Column(db.String(12), default="OWNED")  # OWNED LEASED SHARED
    irrigation = db.Column(db.String(20))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    verified = db.Column(db.Boolean, default=False)
    verified_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    document_id = db.Column(db.Integer, db.ForeignKey("documents.id", use_alter=True))

    def __str__(self):
        return f"Sy.No. {self.survey_no}, {self.village} ({self.area_hectare} ha)"


class CropRecord(TimestampMixin, db.Model):
    __tablename__ = "crop_records"
    id = db.Column(db.Integer, primary_key=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("farmers.id"), nullable=False, index=True)
    landholding_id = db.Column(db.Integer, db.ForeignKey("landholdings.id"))
    season = db.Column(db.String(10), nullable=False)  # KHARIF RABI ZAID
    year = db.Column(db.Integer, nullable=False)
    commodity_id = db.Column(db.Integer, db.ForeignKey("commodities.id"), nullable=False)
    variety_id = db.Column(db.Integer, db.ForeignKey("varieties.id"))
    area_hectare = db.Column(db.Numeric(10, 3))
    sowing_date = db.Column(db.Date)
    expected_harvest = db.Column(db.Date)
    expected_yield_qtl = db.Column(db.Numeric(12, 3))

    commodity = db.relationship("Commodity")
    landholding = db.relationship("Landholding")


class BankAccount(TimestampMixin, db.Model):
    __tablename__ = "bank_accounts"
    id = db.Column(db.Integer, primary_key=True)
    owner_type = db.Column(db.String(20), nullable=False, index=True)  # farmer|buyer|transporter|apmc
    owner_id = db.Column(db.Integer, nullable=False, index=True)
    holder_name = db.Column(db.String(120), nullable=False)
    account_no_enc = db.Column(db.Text, nullable=False)  # Fernet-encrypted
    account_masked = db.Column(db.String(24), nullable=False)
    ifsc = db.Column(db.String(11), nullable=False)
    bank_name = db.Column(db.String(120))
    branch = db.Column(db.String(120))
    upi_vpa = db.Column(db.String(80))
    is_primary = db.Column(db.Boolean, default=True)
    verified = db.Column(db.Boolean, default=False)
    verification_ref = db.Column(db.String(64))
    verified_name = db.Column(db.String(120))
    verified_at = db.Column(db.DateTime)

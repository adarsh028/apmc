"""Module 7 (masters) - Commodity, variety, grade and quality-parameter masters."""
from app.extensions import db
from app.models.base import SerializeMixin, TimestampMixin


class Commodity(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "commodities"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(12), unique=True, nullable=False)
    name = db.Column(db.String(80), nullable=False)
    name_hi = db.Column(db.String(80))
    name_mr = db.Column(db.String(80))
    category = db.Column(db.String(30))  # CEREAL PULSE OILSEED FIBRE VEGETABLE FRUIT SPICE
    unit = db.Column(db.String(8), default="QTL")  # QTL | KG | MT
    hsn_code = db.Column(db.String(10))
    perishable = db.Column(db.Boolean, default=False)
    msp_per_unit = db.Column(db.Numeric(12, 2))
    active = db.Column(db.Boolean, default=True)

    varieties = db.relationship("Variety", backref="commodity", lazy="dynamic")
    grades = db.relationship("Grade", backref="commodity", lazy="dynamic", order_by="Grade.rank")
    parameters = db.relationship("QualityParameter", backref="commodity", lazy="dynamic")

    def local_name(self, lang="en"):
        return {"hi": self.name_hi, "mr": self.name_mr}.get(lang) or self.name

    def __str__(self):
        return self.name


class Variety(db.Model):
    __tablename__ = "varieties"
    id = db.Column(db.Integer, primary_key=True)
    commodity_id = db.Column(db.Integer, db.ForeignKey("commodities.id"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    active = db.Column(db.Boolean, default=True)

    def __str__(self):
        return self.name


class Grade(db.Model):
    __tablename__ = "grades"
    id = db.Column(db.Integer, primary_key=True)
    commodity_id = db.Column(db.Integer, db.ForeignKey("commodities.id"), nullable=False, index=True)
    code = db.Column(db.String(10), nullable=False)  # FAQ, A, B, C, REJECT
    name = db.Column(db.String(60), nullable=False)
    rank = db.Column(db.Integer, default=1)  # 1 = best
    specs = db.relationship("GradeSpec", backref="grade", lazy="joined")

    def __str__(self):
        return f"{self.code} - {self.name}"


class QualityParameter(db.Model):
    __tablename__ = "quality_parameters"
    id = db.Column(db.Integer, primary_key=True)
    commodity_id = db.Column(db.Integer, db.ForeignKey("commodities.id"), nullable=False, index=True)
    code = db.Column(db.String(20), nullable=False)  # MOISTURE IMPURITY DAMAGE FOREIGN BROKEN OIL ...
    name = db.Column(db.String(60), nullable=False)
    unit = db.Column(db.String(10), default="%")
    higher_is_better = db.Column(db.Boolean, default=False)
    min_value = db.Column(db.Float)
    max_value = db.Column(db.Float)
    mandatory = db.Column(db.Boolean, default=True)
    lab_only = db.Column(db.Boolean, default=False)


class GradeSpec(db.Model):
    """Limit of one parameter for one grade, e.g. Soybean FAQ: moisture <= 12."""

    __tablename__ = "grade_specs"
    id = db.Column(db.Integer, primary_key=True)
    grade_id = db.Column(db.Integer, db.ForeignKey("grades.id"), nullable=False, index=True)
    parameter_id = db.Column(db.Integer, db.ForeignKey("quality_parameters.id"), nullable=False)
    limit_value = db.Column(db.Float, nullable=False)
    parameter = db.relationship("QualityParameter")

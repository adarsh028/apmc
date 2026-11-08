"""Shared model mixins and column types."""
from app.extensions import db
from app.utils.helpers import utcnow

Money = db.Numeric(14, 2)
Quantity = db.Numeric(12, 3)
Percent = db.Numeric(7, 3)


class TimestampMixin:
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class AuthorMixin:
    @db.declared_attr
    def created_by_id(cls):  # noqa: N805
        return db.Column(db.Integer, db.ForeignKey("users.id", use_alter=True), nullable=True)


class SoftDeleteMixin:
    deleted_at = db.Column(db.DateTime, nullable=True)

    @property
    def is_deleted(self):
        return self.deleted_at is not None


class SerializeMixin:
    __serialize_exclude__: tuple = ()

    def to_dict(self, exclude=()):
        from datetime import date, datetime
        from decimal import Decimal

        out = {}
        for col in self.__table__.columns:
            if col.name in self.__serialize_exclude__ or col.name in exclude:
                continue
            v = getattr(self, col.name)
            if isinstance(v, (datetime, date)):
                v = v.isoformat()
            elif isinstance(v, Decimal):
                v = float(v)
            out[col.name] = v
        return out

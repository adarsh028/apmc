"""Module 1 - Identity and Access Management."""
from flask_login import UserMixin

from app.extensions import db
from app.models.base import SerializeMixin, TimestampMixin
from app.utils.helpers import utcnow


class User(UserMixin, TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "users"
    __serialize_exclude__ = ("password_hash", "totp_secret_enc")

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    email = db.Column(db.String(120), unique=True, nullable=True, index=True)
    phone = db.Column(db.String(15), unique=True, nullable=True, index=True)
    full_name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=True, index=True)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=True)
    designation = db.Column(db.String(80))
    preferred_lang = db.Column(db.String(5), default="en")

    is_active_flag = db.Column(db.Boolean, default=True, nullable=False)
    activated_at = db.Column(db.DateTime)
    is_locked = db.Column(db.Boolean, default=False, nullable=False)
    locked_until = db.Column(db.DateTime)
    failed_logins = db.Column(db.Integer, default=0, nullable=False)
    password_changed_at = db.Column(db.DateTime, default=utcnow)
    must_change_password = db.Column(db.Boolean, default=False)

    mfa_enabled = db.Column(db.Boolean, default=False, nullable=False)
    mfa_method = db.Column(db.String(10), default="TOTP")  # TOTP | SMS
    totp_secret_enc = db.Column(db.Text)

    last_login_at = db.Column(db.DateTime)
    last_login_ip = db.Column(db.String(45))

    apmc = db.relationship("Apmc", foreign_keys=[apmc_id])
    department = db.relationship("Department", foreign_keys=[department_id])

    @property
    def is_active(self):
        return bool(self.is_active_flag)

    @property
    def role_label(self):
        from app.utils.permissions import Role

        return Role.LABELS.get(self.role, self.role)

    _perm_cache = None

    def permissions(self) -> set:
        if self._perm_cache is None:
            rows = RolePermission.query.filter_by(role=self.role).all()
            if rows:
                self._perm_cache = {r.permission for r in rows}
            else:
                from app.utils.permissions import DEFAULT_ROLE_PERMISSIONS

                self._perm_cache = set(DEFAULT_ROLE_PERMISSIONS.get(self.role, []))
        return self._perm_cache

    def can(self, perm: str) -> bool:
        from app.utils.permissions import Role

        return self.role == Role.ADMIN or perm in self.permissions()

    @property
    def party(self):
        """The farmer/buyer/transporter/driver/commission-agent profile linked to this user."""
        from app.models.buyer import Buyer
        from app.models.farmer import Farmer
        from app.models.transport import Driver, Transporter
        from app.models.yard import CommissionAgent

        model = {"farmer": Farmer, "buyer": Buyer, "transporter": Transporter, "driver": Driver,
                 "commission_agent": CommissionAgent}.get(self.role)
        if model is None:
            return None
        return model.query.filter_by(user_id=self.id).first()

    def __repr__(self):
        return f"<User {self.username} {self.role}>"


class RolePermission(db.Model):
    __tablename__ = "role_permissions"
    id = db.Column(db.Integer, primary_key=True)
    role = db.Column(db.String(20), nullable=False, index=True)
    permission = db.Column(db.String(60), nullable=False)
    __table_args__ = (db.UniqueConstraint("role", "permission", name="uq_role_permission"),)


class UserSession(db.Model):
    """Device / session management - each login gets a revocable session record."""

    __tablename__ = "user_sessions"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    session_key = db.Column(db.String(64), unique=True, nullable=False)
    ip = db.Column(db.String(45))
    user_agent = db.Column(db.String(255))
    device_label = db.Column(db.String(120))
    created_at = db.Column(db.DateTime, default=utcnow)
    last_seen_at = db.Column(db.DateTime, default=utcnow)
    revoked_at = db.Column(db.DateTime)
    mfa_passed = db.Column(db.Boolean, default=False)

    user = db.relationship("User", backref=db.backref("sessions", lazy="dynamic"))

    @property
    def active(self):
        return self.revoked_at is None


class OtpChallenge(db.Model):
    __tablename__ = "otp_challenges"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    phone = db.Column(db.String(15))
    purpose = db.Column(db.String(30), nullable=False)  # LOGIN, RESET, DELIVERY, ACTIVATE
    ref = db.Column(db.String(64), index=True)
    code_hash = db.Column(db.String(128), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    attempts = db.Column(db.Integer, default=0)
    consumed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow)


class ApiKey(db.Model):
    __tablename__ = "api_keys"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    key_prefix = db.Column(db.String(12), unique=True, nullable=False, index=True)
    key_hash = db.Column(db.String(128), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    scopes = db.Column(db.String(255), default="read")
    active = db.Column(db.Boolean, default=True)
    expires_at = db.Column(db.DateTime)
    last_used_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow)
    revoked_at = db.Column(db.DateTime)

    user = db.relationship("User")

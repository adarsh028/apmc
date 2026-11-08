"""Typed system settings with config fallbacks."""
import json

from flask import current_app

from app.extensions import db
from app.models.admin import SystemSetting

DEFAULTS = {
    # key: (value, type, group, description)
    "platform.maintenance_mode": (False, "bool", "general", "Block non-admin logins"),
    "platform.support_phone": ("1800-000-0000", "str", "general", "Helpline shown in footer"),
    "security.max_login_attempts": (5, "int", "security", "Failed logins before lockout"),
    "security.lockout_minutes": (15, "int", "security", "Lockout duration"),
    "security.mfa_required_staff": (False, "bool", "security", "Force MFA for APMC staff"),
    "auction.default_duration_minutes": (60, "int", "auction", "Default auction length"),
    "auction.anti_snipe_seconds": (60, "int", "auction", "Extend auction if bid in last N seconds"),
    "auction.farmer_accept_hours": (24, "int", "auction", "Hours for farmer to accept winning bid"),
    "payment.due_hours": (48, "int", "payment", "Hours for buyer to pay after sale"),
    "logistics.route_deviation_km": (10.0, "float", "logistics", "Corridor width before deviation alert"),
    "logistics.delay_grace_minutes": (60, "int", "logistics", "Grace before shipment marked delayed"),
    "logistics.delivery_otp_minutes": (30, "int", "logistics", "Delivery OTP validity"),
    "fraud.duplicate_scan_km": (50.0, "float", "fraud", "Distance for duplicate seal scan rule"),
    "fraud.duplicate_scan_minutes": (30, "int", "fraud", "Time window for duplicate seal scan rule"),
    "fraud.auto_suspend_risk": (90, "int", "fraud", "Auto-suspend a seal when risk >= this"),
    "quality.quantity_tolerance_pct": (1.0, "float", "quality", "Allowed weight variation at delivery"),
    "documents.expiry_reminder_days": (30, "int", "documents", "Remind before document expiry"),
    "documents.retention_years": (8, "int", "documents", "Default record retention"),
    "workflow.require_apmc_auction_approval": (True, "bool", "workflow", "APMC must approve auction results"),
    "workflow.require_lot_verification": (True, "bool", "workflow", "APMC must verify lots before inspection"),
}


def _cast(value, vtype):
    if value is None:
        return None
    if vtype == "int":
        return int(value)
    if vtype == "float":
        return float(value)
    if vtype == "bool":
        return str(value).lower() in ("1", "true", "yes", "on")
    if vtype == "json":
        return json.loads(value) if isinstance(value, str) else value
    return value


def get(key, default=None):
    row = db.session.get(SystemSetting, key)
    if row is not None:
        return _cast(row.value, row.value_type)
    if key in DEFAULTS:
        return DEFAULTS[key][0]
    return default if default is not None else current_app.config.get(key)


def set_value(key, value, user_id=None):
    row = db.session.get(SystemSetting, key)
    vtype = DEFAULTS.get(key, (None, "str"))[1]
    if row is None:
        d = DEFAULTS.get(key, (None, "str", "general", ""))
        row = SystemSetting(key=key, value_type=d[1], group=d[2], description=d[3])
        db.session.add(row)
    _cast(value, row.value_type or vtype)  # validate
    row.value = json.dumps(value) if row.value_type == "json" and not isinstance(value, str) else str(value)
    row.updated_by_id = user_id
    return row


def ensure_defaults():
    for key, (val, vtype, group, desc) in DEFAULTS.items():
        if db.session.get(SystemSetting, key) is None:
            db.session.add(SystemSetting(key=key, value=str(val), value_type=vtype, group=group, description=desc))

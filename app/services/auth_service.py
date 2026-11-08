"""Module 1 - Identity & access: registration, login with lockout, MFA (TOTP / SMS OTP), sessions, reset."""
import re
import secrets
from datetime import timedelta

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from flask import current_app, session
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.models.identity import OtpChallenge, User, UserSession
from app.services import audit_service, notification_service, settings_service
from app.services.errors import ValidationError
from app.utils.crypto import decrypt_field, encrypt_field, random_otp
from app.utils.helpers import client_ip, utcnow
from app.utils.permissions import Role

ph = PasswordHasher()
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.]{3,32}$")


def hash_password(pw):
    return ph.hash(pw)


def check_password(user, pw):
    try:
        ok = ph.verify(user.password_hash, pw)
        if ok and ph.check_needs_rehash(user.password_hash):
            user.password_hash = ph.hash(pw)
        return ok
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def validate_password(pw, user=None):
    errs = []
    if len(pw or "") < current_app.config["PASSWORD_MIN_LENGTH"]:
        errs.append(f"at least {current_app.config['PASSWORD_MIN_LENGTH']} characters")
    if not re.search(r"[A-Z]", pw or ""):
        errs.append("an uppercase letter")
    if not re.search(r"[a-z]", pw or ""):
        errs.append("a lowercase letter")
    if not re.search(r"\d", pw or ""):
        errs.append("a digit")
    if user and user.username.lower() in (pw or "").lower():
        errs.append("must not contain the username")
    if errs:
        raise ValidationError("Password must contain " + ", ".join(errs), details={"password": errs})


def register(data, role=None, created_by=None, apmc_id=None):
    role = role or data.get("role")
    if created_by is None and role not in Role.SELF_REGISTER:
        raise ValidationError("This role cannot self-register")
    if role not in Role.ALL:
        raise ValidationError("Invalid role")
    username = (data.get("username") or "").strip()
    if not USERNAME_RE.match(username):
        raise ValidationError("Username must be 3-32 letters, digits, '_' or '.'", details={"username": "invalid"})
    email = (data.get("email") or "").strip().lower() or None
    phone = re.sub(r"\D", "", data.get("phone") or "") or None
    if phone and not re.match(r"^[6-9]\d{9}$", phone):
        raise ValidationError("Enter a valid 10-digit mobile number", details={"phone": "invalid"})
    if not data.get("full_name"):
        raise ValidationError("Full name is required", details={"full_name": "required"})
    if User.query.filter(db.func.lower(User.username) == username.lower()).first():
        raise ValidationError("Username is already taken", details={"username": "taken"})
    if email and User.query.filter_by(email=email).first():
        raise ValidationError("Email is already registered", details={"email": "taken"})
    if phone and User.query.filter_by(phone=phone).first():
        raise ValidationError("Mobile number is already registered", details={"phone": "taken"})
    pw = data.get("password") or ""
    if created_by is None and pw != data.get("confirm_password"):
        raise ValidationError("Passwords do not match", details={"confirm_password": "mismatch"})
    u = User(username=username, email=email, phone=phone, full_name=data["full_name"].strip(), role=role,
             apmc_id=apmc_id or data.get("apmc_id") or None, designation=data.get("designation"),
             preferred_lang=data.get("preferred_lang") or "en", is_active_flag=True, activated_at=utcnow(),
             must_change_password=created_by is not None)
    validate_password(pw, u)
    u.password_hash = hash_password(pw)
    db.session.add(u)
    db.session.flush()
    audit_service.log("user_registered", "AUTH", u, user=created_by if isinstance(created_by, User) else u,
                      remarks=f"role={role}")
    notification_service.notify(u, "account.registered", {"name": u.full_name, "role": u.role_label})
    return u


def authenticate(username, password):
    """Returns (user, needs_mfa). Raises ValidationError with a generic message on failure."""
    u = User.query.filter((db.func.lower(User.username) == (username or "").strip().lower()) |
                          (User.email == (username or "").strip().lower()) |
                          (User.phone == (username or "").strip())).first()
    generic = ValidationError("Invalid username or password")
    if u is None:
        audit_service.log("login_failed", "AUTH", entity_type="User", entity_id=(username or "")[:60], result="FAILURE",
                          remarks="unknown user")
        raise generic
    now = utcnow()
    if u.is_locked and u.locked_until and u.locked_until > now:
        mins = int((u.locked_until - now).total_seconds() // 60) + 1
        audit_service.log("login_blocked", "SECURITY", u, result="DENIED", user=u, remarks="account locked")
        raise ValidationError(f"Account is locked. Try again in {mins} minute(s).")
    if u.is_locked and u.locked_until and u.locked_until <= now:
        u.is_locked, u.failed_logins = False, 0
    if not u.is_active:
        raise ValidationError("Account is deactivated. Contact the APMC.")
    if settings_service.get("platform.maintenance_mode") and u.role != Role.ADMIN:
        raise ValidationError("The system is under maintenance. Please try later.")
    if not check_password(u, password or ""):
        u.failed_logins = (u.failed_logins or 0) + 1
        max_attempts = int(settings_service.get("security.max_login_attempts"))
        remarks = f"attempt {u.failed_logins}/{max_attempts}"
        if u.failed_logins >= max_attempts:
            minutes = int(settings_service.get("security.lockout_minutes"))
            u.is_locked, u.locked_until = True, now + timedelta(minutes=minutes)
            remarks += " - locked"
            notification_service.notify(u, "auth.locked", {"minutes": minutes}, channels=["IN_APP", "SMS", "EMAIL"],
                                        force=True)
        audit_service.log("login_failed", "AUTH", u, result="FAILURE", user=u, remarks=remarks)
        db.session.commit()
        raise generic
    u.failed_logins = 0
    needs_mfa = u.mfa_enabled or (settings_service.get("security.mfa_required_staff") and u.role in Role.STAFF
                                  and u.totp_secret_enc)
    return u, bool(needs_mfa)


def start_session(u, user_agent="", mfa_passed=False):
    key = secrets.token_hex(24)
    us = UserSession(user_id=u.id, session_key=key, ip=client_ip(), user_agent=(user_agent or "")[:255],
                     device_label=_device_label(user_agent), mfa_passed=mfa_passed)
    db.session.add(us)
    session["sid"] = key
    session.permanent = True
    u.last_login_at, u.last_login_ip = utcnow(), client_ip()
    audit_service.log("login", "AUTH", u, user=u, remarks=us.device_label)
    from app.services import fraud_service

    fraud_service.on_login(u, client_ip())
    return us


def _device_label(ua):
    ua = ua or ""
    os_ = "Android" if "Android" in ua else "iPhone" if "iPhone" in ua else "Windows" if "Windows" in ua else \
        "Mac" if "Mac OS" in ua else "Linux" if "Linux" in ua else "Unknown OS"
    br = "Edge" if "Edg/" in ua else "Chrome" if "Chrome" in ua else "Firefox" if "Firefox" in ua else \
        "Safari" if "Safari" in ua else "Browser"
    return f"{br} on {os_}"


def end_session(u):
    key = session.pop("sid", None)
    if key:
        us = UserSession.query.filter_by(session_key=key).first()
        if us and us.revoked_at is None:
            us.revoked_at = utcnow()
    audit_service.log("logout", "AUTH", u, user=u)


def revoke_session(u, session_id):
    us = UserSession.query.filter_by(id=session_id, user_id=u.id).first()
    if us is None:
        raise ValidationError("Session not found")
    us.revoked_at = utcnow()
    audit_service.log("session_revoked", "SECURITY", u, user=u, remarks=us.device_label)


# ---------------------------------------------------------------- OTP (SMS)
def issue_otp(user, purpose, phone=None, ref=None):
    ttl = current_app.config["OTP_TTL_SECONDS"]
    recent = OtpChallenge.query.filter(OtpChallenge.user_id == getattr(user, "id", None),
                                       OtpChallenge.purpose == purpose,
                                       OtpChallenge.created_at >= utcnow() - timedelta(seconds=30)).first()
    if recent:
        raise ValidationError("Please wait 30 seconds before requesting another OTP")
    code = random_otp()
    ch = OtpChallenge(user_id=getattr(user, "id", None), phone=phone or getattr(user, "phone", None), purpose=purpose,
                      ref=ref, code_hash=generate_password_hash(code), expires_at=utcnow() + timedelta(seconds=ttl))
    db.session.add(ch)
    if user is not None:
        notification_service.notify(user, "auth.otp", {"otp": code, "minutes": ttl // 60}, channels=["SMS"], force=True)
    db.session.flush()
    return ch, code


def verify_otp(user, purpose, code, ref=None):
    ch = (OtpChallenge.query.filter_by(user_id=getattr(user, "id", None), purpose=purpose, consumed_at=None)
          .filter(OtpChallenge.ref == ref if ref else True).order_by(OtpChallenge.id.desc()).first())
    if ch is None or ch.expires_at < utcnow():
        raise ValidationError("OTP expired. Request a new one.")
    if ch.attempts >= 5:
        raise ValidationError("Too many attempts. Request a new OTP.")
    if not check_password_hash(ch.code_hash, (code or "").strip()):
        ch.attempts += 1
        db.session.commit()
        raise ValidationError("Incorrect OTP")
    ch.consumed_at = utcnow()
    return True


# ---------------------------------------------------------------- TOTP
def totp_provisioning(user):
    secret = pyotp.random_base32()
    session["pending_totp"] = secret
    uri = pyotp.TOTP(secret).provisioning_uri(name=user.username, issuer_name="APMC e-Seal")
    return secret, uri


def enable_mfa(user, method, code):
    if method == "TOTP":
        secret = session.get("pending_totp")
        if not secret or not pyotp.TOTP(secret).verify((code or "").strip(), valid_window=1):
            raise ValidationError("Invalid authenticator code")
        user.totp_secret_enc = encrypt_field(secret)
        session.pop("pending_totp", None)
    elif method == "SMS":
        if not user.phone:
            raise ValidationError("Add a mobile number first")
        verify_otp(user, "MFA_SETUP", code)
    else:
        raise ValidationError("Invalid MFA method")
    user.mfa_enabled, user.mfa_method = True, method
    audit_service.log("mfa_enabled", "SECURITY", user, user=user, remarks=method)


def disable_mfa(user, password):
    if not check_password(user, password):
        raise ValidationError("Password incorrect")
    user.mfa_enabled, user.totp_secret_enc = False, None
    audit_service.log("mfa_disabled", "SECURITY", user, user=user)


def verify_mfa(user, code):
    if user.mfa_method == "TOTP" and user.totp_secret_enc:
        secret = decrypt_field(user.totp_secret_enc)
        if not secret or not pyotp.TOTP(secret).verify((code or "").strip(), valid_window=1):
            audit_service.log("mfa_failed", "SECURITY", user, user=user, result="FAILURE")
            raise ValidationError("Invalid authenticator code")
        return True
    return verify_otp(user, "LOGIN", code)


# ---------------------------------------------------------------- password reset / change
def _serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="pw-reset")


def reset_token(user):
    return _serializer().dumps({"uid": user.id, "ph": user.password_hash[-12:]})


def request_reset(identifier):
    u = User.query.filter((User.email == (identifier or "").lower()) | (User.phone == identifier) |
                          (User.username == identifier)).first()
    if u is None:
        return None  # do not reveal existence
    token = reset_token(u)
    base = current_app.config["PLATFORM_BASE_URL"].rstrip("/")
    link = f"{base}/auth/reset/{token}"
    notification_service.notify(u, "auth.otp", {"otp": f"reset link {link}", "minutes": 60},
                                channels=["EMAIL", "SMS"], force=True)
    audit_service.log("password_reset_requested", "SECURITY", u, user=u)
    return token


def reset_password(token, new_pw):
    try:
        data = _serializer().loads(token, max_age=3600)
    except SignatureExpired as exc:
        raise ValidationError("Reset link expired") from exc
    except BadSignature as exc:
        raise ValidationError("Invalid reset link") from exc
    u = db.session.get(User, data["uid"])
    if u is None or u.password_hash[-12:] != data["ph"]:
        raise ValidationError("Reset link already used")
    validate_password(new_pw, u)
    u.password_hash = hash_password(new_pw)
    u.password_changed_at, u.is_locked, u.failed_logins, u.must_change_password = utcnow(), False, 0, False
    for s in u.sessions.filter(UserSession.revoked_at.is_(None)):
        s.revoked_at = utcnow()
    audit_service.log("password_reset", "SECURITY", u, user=u)
    return u


def change_password(u, current, new, confirm):
    if not check_password(u, current):
        raise ValidationError("Current password is incorrect")
    if new != confirm:
        raise ValidationError("Passwords do not match")
    if current == new:
        raise ValidationError("New password must differ from the current password")
    validate_password(new, u)
    u.password_hash = hash_password(new)
    u.password_changed_at, u.must_change_password = utcnow(), False
    audit_service.log("password_changed", "SECURITY", u, user=u)


def set_active(target, active, admin, reason=None):
    target.is_active_flag = bool(active)
    if not active:
        for s in target.sessions.filter(UserSession.revoked_at.is_(None)):
            s.revoked_at = utcnow()
    else:
        target.is_locked, target.failed_logins = False, 0
    audit_service.log("user_activated" if active else "user_deactivated", "SECURITY", target, user=admin, remarks=reason)


def unlock(target, admin):
    target.is_locked, target.locked_until, target.failed_logins = False, None, 0
    audit_service.log("user_unlocked", "SECURITY", target, user=admin)

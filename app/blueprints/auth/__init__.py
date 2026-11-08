"""Module 1 (UI) - authentication, registration, onboarding, MFA, sessions."""
import base64
import io

import qrcode
from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from app.extensions import db, limiter
from app.models.apmc import Apmc
from app.models.identity import User, UserSession
from app.models.kyc import KycIdType
from app.services import auth_service, kyc_service, party_service
from app.services.errors import ServiceError
from app.utils.permissions import Role
from app.utils.web import form_data, run

bp = Blueprint("auth", __name__, url_prefix="/auth")


def _safe_next(target):
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return url_for("dashboard.index")


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("20 per minute", methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    if request.method == "POST":
        try:
            user, needs_mfa = auth_service.authenticate(request.form.get("username"), request.form.get("password"))
        except ServiceError as e:
            db.session.commit()  # persist failed-attempt counters / audit
            flash(e.message, "danger")
            return render_template("auth/login.html", username=request.form.get("username")), 401
        if needs_mfa:
            session["mfa_uid"] = user.id
            session["mfa_next"] = request.args.get("next")
            session["mfa_remember"] = bool(request.form.get("remember"))
            if user.mfa_method == "SMS":
                auth_service.issue_otp(user, "LOGIN")
            db.session.commit()
            return redirect(url_for("auth.mfa"))
        auth_service.start_session(user, request.user_agent.string)
        login_user(user, remember=bool(request.form.get("remember")))
        db.session.commit()
        if user.must_change_password:
            flash("Please change your temporary password.", "warning")
            return redirect(url_for("auth.security"))
        return redirect(_safe_next(request.args.get("next")))
    return render_template("auth/login.html")


@bp.route("/mfa", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def mfa():
    uid = session.get("mfa_uid")
    user = db.session.get(User, uid) if uid else None
    if user is None:
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        if request.form.get("resend") and user.mfa_method == "SMS":
            _, resp, _ = run(lambda: auth_service.issue_otp(user, "LOGIN"), "A new OTP has been sent.", url_for("auth.mfa"))
            return resp
        try:
            auth_service.verify_mfa(user, request.form.get("code"))
        except ServiceError as e:
            db.session.commit()
            flash(e.message, "danger")
            return render_template("auth/mfa.html", user=user), 401
        nxt, remember = session.pop("mfa_next", None), session.pop("mfa_remember", False)
        session.pop("mfa_uid", None)
        auth_service.start_session(user, request.user_agent.string, mfa_passed=True)
        login_user(user, remember=remember)
        db.session.commit()
        return redirect(_safe_next(nxt))
    return render_template("auth/mfa.html", user=user)


@bp.post("/logout")
@login_required
def logout():
    auth_service.end_session(current_user)
    db.session.commit()
    logout_user()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    apmcs = Apmc.query.filter_by(active=True).order_by(Apmc.name).all()
    if request.method == "POST":
        data = form_data()
        if data.get("role") not in Role.SELF_REGISTER:
            flash("Choose farmer, buyer or transporter", "danger")
            return render_template("auth/register.html", apmcs=apmcs, data=data), 400
        if not request.form.get("accept_terms"):
            flash("Please accept the terms of use", "danger")
            return render_template("auth/register.html", apmcs=apmcs, data=data), 400
        try:
            u = auth_service.register(data, apmc_id=int(data.get("apmc_id") or 0) or None)
            db.session.commit()
        except ServiceError as e:
            db.session.rollback()
            flash(e.message, "danger")
            return render_template("auth/register.html", apmcs=apmcs, data=data, errors=e.details), 400
        auth_service.start_session(u, request.user_agent.string)
        login_user(u)
        db.session.commit()
        flash("Account created. Complete your profile and KYC to get APMC approval.", "success")
        return redirect(url_for("auth.onboarding"))
    return render_template("auth/register.html", apmcs=apmcs, data={"role": request.args.get("role", "farmer")})


# ----------------------------------------------------------------- onboarding (profile + KYC + bank)
@bp.route("/onboarding", methods=["GET", "POST"])
@login_required
def onboarding():
    role = current_user.role
    if role not in Role.SELF_REGISTER:
        return redirect(url_for("auth.profile"))
    party = current_user.party
    apmcs = Apmc.query.filter_by(active=True).order_by(Apmc.name).all()
    if request.method == "POST" and request.form.get("step") == "profile":
        data = form_data(dates=("dob", "licence_valid_from", "licence_valid_to"), floats=("lat", "lng"))
        apmc_id = int(data.get("apmc_id") or current_user.apmc_id or 0)

        def save():
            if party is None:
                fn = {"farmer": party_service.create_farmer, "buyer": party_service.create_buyer,
                      "transporter": party_service.create_transporter}[role]
                p = fn(current_user, data, apmc_id)
                current_user.apmc_id = apmc_id
                return p
            fn = {"farmer": party_service.update_farmer, "buyer": party_service.update_buyer}.get(role)
            if fn:
                return fn(party, data, current_user)
            for k in ("name", "contact_name", "mobile", "email", "address"):
                if data.get(k):
                    setattr(party, k, data[k])
            return party

        _, resp, err = run(save, "Profile saved.", url_for("auth.onboarding"))
        if err is not None:
            return render_template("auth/onboarding.html", party=party, apmcs=apmcs, data=data, errors=err.details,
                                   kyc=[], banks=[], id_types=[], KycIdType=KycIdType)
        return resp
    kyc = kyc_service.history(party) if party else []
    banks = party_service.bank_accounts(role, party.id) if party else []
    id_types = kyc_service.ALLOWED.get(role, [])
    return render_template("auth/onboarding.html", party=party, apmcs=apmcs, data=party.to_dict() if party else {},
                           kyc=kyc, banks=banks, id_types=id_types, KycIdType=KycIdType, errors={})


@bp.post("/onboarding/kyc")
@login_required
def onboarding_kyc():
    party = current_user.party
    if party is None:
        abort(400)
    kv, resp, _ = run(lambda: kyc_service.verify(party, request.form.get("id_type"), request.form.get("id_value"),
                                                 current_user, consent=bool(request.form.get("consent")),
                                                 method=request.form.get("method") or "ONLINE"),
                      redirect_to=url_for("auth.onboarding"))
    if kv is not None:
        flash(f"{KycIdType.LABELS.get(kv.id_type)} {kv.masked_value}: {kv.status}. {kv.remarks or ''}",
              "success" if kv.status == "VERIFIED" else "danger")
    return resp


@bp.post("/onboarding/bank")
@login_required
def onboarding_bank():
    party = current_user.party
    if party is None:
        abort(400)
    _, resp, _ = run(lambda: party_service.add_bank_account(current_user.role, party.id, form_data(), current_user),
                     "Bank account verified (penny-drop) and saved.", url_for("auth.onboarding"))
    return resp


# ----------------------------------------------------------------- profile / security / sessions
@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        data = form_data()

        def save():
            import re

            from app.services import audit_service

            if data.get("email") and User.query.filter(User.email == data["email"].lower(), User.id != current_user.id).first():
                raise ServiceError("Email already in use")
            phone = re.sub(r"\D", "", data.get("phone") or "") or None
            if phone and User.query.filter(User.phone == phone, User.id != current_user.id).first():
                raise ServiceError("Mobile already in use")
            current_user.full_name = data.get("full_name") or current_user.full_name
            current_user.email = (data.get("email") or "").lower() or None
            current_user.phone = phone
            if data.get("preferred_lang") in ("en", "hi", "mr"):
                current_user.preferred_lang = data["preferred_lang"]
                session["lang"] = data["preferred_lang"]
            audit_service.log("profile_updated", "RECORD", current_user)

        _, resp, _ = run(save, "Profile updated.", url_for("auth.profile"))
        return resp
    return render_template("auth/profile.html")


@bp.route("/security", methods=["GET", "POST"])
@login_required
def security():
    totp_uri = qr_data = None
    action = request.form.get("action")
    if request.method == "POST":
        if action == "change_password":
            _, resp, _ = run(lambda: auth_service.change_password(current_user, request.form.get("current"),
                                                                  request.form.get("new"), request.form.get("confirm")),
                             "Password changed.", url_for("auth.security"))
            return resp
        if action == "setup_totp":
            secret, totp_uri = auth_service.totp_provisioning(current_user)
            img = qrcode.make(totp_uri, box_size=6, border=2)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            qr_data = base64.b64encode(buf.getvalue()).decode()
            return render_template("auth/security.html", totp_uri=totp_uri, totp_secret=secret, qr_data=qr_data)
        if action == "setup_sms":
            _, resp, _ = run(lambda: auth_service.issue_otp(current_user, "MFA_SETUP"),
                             "OTP sent to your mobile. Enter it below to enable SMS MFA.", url_for("auth.security", sms=1))
            return resp
        if action == "enable_mfa":
            _, resp, _ = run(lambda: auth_service.enable_mfa(current_user, request.form.get("method"),
                                                             request.form.get("code")),
                             "Multi-factor authentication enabled.", url_for("auth.security"))
            return resp
        if action == "disable_mfa":
            _, resp, _ = run(lambda: auth_service.disable_mfa(current_user, request.form.get("password")),
                             "Multi-factor authentication disabled.", url_for("auth.security"))
            return resp
    return render_template("auth/security.html", totp_uri=None, qr_data=None)


@bp.route("/sessions", methods=["GET", "POST"])
@login_required
def sessions():
    if request.method == "POST":
        sid = request.form.get("session_id", type=int)
        if request.form.get("all"):
            current = session.get("sid")
            from app.utils.helpers import utcnow

            for s in current_user.sessions.filter(UserSession.revoked_at.is_(None), UserSession.session_key != current):
                s.revoked_at = utcnow()
            db.session.commit()
            flash("All other sessions signed out.", "success")
        else:
            _, resp, _ = run(lambda: auth_service.revoke_session(current_user, sid), "Session revoked.",
                             url_for("auth.sessions"))
            return resp
        return redirect(url_for("auth.sessions"))
    rows = current_user.sessions.order_by(UserSession.id.desc()).limit(50).all()
    return render_template("auth/sessions.html", rows=rows, current_key=session.get("sid"))


@bp.route("/forgot", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
def forgot():
    if request.method == "POST":
        auth_service.request_reset(request.form.get("identifier"))
        db.session.commit()
        flash("If the account exists, a reset link has been sent to the registered email/mobile.", "info")
        return redirect(url_for("auth.login"))
    return render_template("auth/forgot.html")


@bp.route("/reset/<token>", methods=["GET", "POST"])
def reset(token):
    if request.method == "POST":
        if request.form.get("password") != request.form.get("confirm"):
            flash("Passwords do not match", "danger")
            return render_template("auth/reset.html")
        _, resp, _ = run(lambda: auth_service.reset_password(token, request.form.get("password")),
                         "Password reset. Please sign in.", url_for("auth.login"))
        return resp
    return render_template("auth/reset.html")

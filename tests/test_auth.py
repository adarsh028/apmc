"""Identity & access: registration, lockout, MFA, sessions, password policy, RBAC, UI pages."""
import pyotp
import pytest

from app.services.errors import ValidationError
from tests.conftest import PASSWORD, login


def test_login_logout_and_dashboard(client, users):
    r = login(client, "officer")
    assert r.status_code == 302
    assert client.get("/dashboard/").status_code == 200
    client.post("/auth/logout")
    assert client.get("/dashboard/").status_code == 302


@pytest.mark.parametrize("username", ["admin", "officer", "inspector", "accounts", "auditor", "farmer", "buyer",
                                      "transporter", "driver"])
def test_every_role_dashboard_renders(client, username):
    assert login(client, username).status_code == 302
    r = client.get("/dashboard/")
    assert r.status_code == 200 and b"<h1>" in r.data


def test_lockout_after_failures(client, users, db):
    for _ in range(5):
        r = login(client, "farmer2", "wrong-password")
        assert r.status_code == 401
    u = users.farmer2
    db.session.refresh(u)
    assert u.is_locked and u.locked_until
    r = login(client, "farmer2", PASSWORD)  # correct password still refused while locked
    assert r.status_code == 401 and b"locked" in r.data


def test_password_policy(app):
    from app.services import auth_service

    for bad in ("short1A", "alllowercase1", "ALLUPPER1", "NoDigitsHere"):
        with pytest.raises(ValidationError):
            auth_service.validate_password(bad)
    auth_service.validate_password("Good#Pass123")


def test_self_registration_roles(client, app):
    r = client.post("/auth/register", data={"role": "farmer", "full_name": "New Farmer", "username": "newfarmer",
                                            "phone": "9812345678", "email": "nf@x.example", "apmc_id": "1",
                                            "password": "Strong#Pass1", "confirm_password": "Strong#Pass1",
                                            "accept_terms": "1"})
    assert r.status_code == 302 and "/auth/onboarding" in r.headers["Location"]
    client.post("/auth/logout")
    r = client.post("/auth/register", data={"role": "admin", "full_name": "Hacker", "username": "hack",
                                            "phone": "9812345670", "password": "Strong#Pass1",
                                            "confirm_password": "Strong#Pass1", "accept_terms": "1", "apmc_id": "1"})
    assert r.status_code == 400


def test_totp_mfa_flow(client, users, db):
    from app.services import auth_service
    from app.utils.crypto import encrypt_field

    u = users.accounts
    secret = pyotp.random_base32()
    u.totp_secret_enc = encrypt_field(secret)
    u.mfa_enabled, u.mfa_method = True, "TOTP"
    db.session.commit()
    r = login(client, "accounts")
    assert r.status_code == 302 and "/auth/mfa" in r.headers["Location"]
    assert client.get("/dashboard/").status_code == 302  # not logged in yet
    r = client.post("/auth/mfa", data={"code": "000000"})
    assert r.status_code == 401
    r = client.post("/auth/mfa", data={"code": pyotp.TOTP(secret).now()})
    assert r.status_code == 302 and client.get("/dashboard/").status_code == 200
    assert auth_service.verify_mfa(u, pyotp.TOTP(secret).now())


def test_session_revocation(client, users, db, app):
    from app.models import UserSession

    login(client, "auditor")
    assert client.get("/dashboard/").status_code == 200
    s = UserSession.query.filter_by(user_id=users.auditor.id).order_by(UserSession.id.desc()).first()
    from app.utils.helpers import utcnow

    s.revoked_at = utcnow()
    db.session.commit()
    from flask import g

    g.pop("_login_user", None)  # the fixture's shared app context caches the user between test requests
    assert client.get("/dashboard/").status_code == 302  # revoked session no longer authenticates


def test_rbac_permissions(users):
    assert users.officer.can("auction.approve") and not users.farmer.can("auction.approve")
    assert users.admin.can("anything.at.all")
    assert users.inspector.can("inspection.perform") and not users.inspector.can("payment.manage")


def test_password_reset_token(app, users, db):
    from app.services import auth_service

    token = auth_service.request_reset("farmer3@farmers.example")
    assert token
    auth_service.reset_password(token, "Brand#New123")
    db.session.commit()
    with pytest.raises(ValidationError):
        auth_service.reset_password(token, "Again#New123")  # single use
    assert auth_service.check_password(users.farmer3, "Brand#New123")


def test_public_pages(client):
    from app.models import Seal

    seal = Seal.query.first()
    r = client.get(f"/verify/{seal.seal_id}?h={seal.payload_hash[:16]}")
    assert r.status_code == 200 and b"AUTHENTIC" in r.data
    assert client.get("/verify/NOPE-123").status_code == 404
    assert client.get("/verify").status_code == 200
    assert client.get("/sw.js").status_code == 200
    assert client.get("/verify/keys/seal.pem").data.startswith(b"-----BEGIN PUBLIC KEY")


@pytest.mark.parametrize("lang,text", [("hi", "साइन इन करें"), ("mr", "लॉगिन करा")])
def test_translations(client, lang, text):
    r = client.get(f"/auth/login?lang={lang}")
    assert r.status_code == 200 and text in r.get_data(as_text=True)
    assert f'lang="{lang}"' in r.get_data(as_text=True)

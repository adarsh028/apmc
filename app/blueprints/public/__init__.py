"""Public pages: landing, public seal verification (QR target), PWA service worker."""
from flask import Blueprint, current_app, redirect, render_template, request, send_from_directory, url_for
from flask_login import current_user

from app.extensions import db, limiter
from app.models.seal import SealEvent
from app.services import ledger_service, seal_service
from app.utils.crypto import public_key_pem

bp = Blueprint("public", __name__)


@bp.get("/")
def home():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    return redirect(url_for("auth.login"))


@bp.route("/verify", methods=["GET", "POST"])
@limiter.limit("60 per minute")
def verify_lookup():
    code = (request.values.get("code") or "").strip()
    if code:
        s = seal_service.find(code)
        if s:
            return redirect(url_for("public.verify", seal_id=s.seal_id))
        return render_template("public/verify.html", seal=None, code=code, not_found=True)
    return render_template("public/verify.html", seal=None, code="")


@bp.get("/verify/<seal_id>")
@limiter.limit("60 per minute")
def verify(seal_id):
    """Target of the QR code. Records a PUBLIC scan and shows authenticity, status and custody chain
    (no personal data: farmer/buyer identities are not exposed)."""
    presented = request.args.get("h")
    seal, scan = seal_service.scan(seal_id, "PUBLIC", current_user if current_user.is_authenticated else None,
                                   method="QR", presented_hash=presented,
                                   lat=request.args.get("lat", type=float), lng=request.args.get("lng", type=float))
    db.session.commit()
    if seal is None:
        return render_template("public/verify.html", seal=None, code=seal_id, not_found=True), 404
    integ = seal_service.integrity(seal)
    events = seal.events.filter(SealEvent.event_type.notlike("SCAN_%")).order_by(SealEvent.id).all()
    ledger = ledger_service.entries_for(seal.seal_id)
    import json

    payload = json.loads(seal.payload_json)
    return render_template("public/verify.html", seal=seal, scan=scan, integ=integ, events=events, ledger=ledger,
                           payload=payload, code=seal_id)


@bp.get("/verify/keys/seal.pem")
def seal_public_key():
    return current_app.response_class(public_key_pem("seal"), mimetype="application/x-pem-file")


@bp.get("/sw.js")
def service_worker():
    resp = send_from_directory(current_app.static_folder + "/js", "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@bp.get("/offline")
def offline():
    return render_template("public/offline.html")

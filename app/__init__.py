"""Application factory."""
import importlib
import json
import logging
import os
import pkgutil
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv
from flask import Flask, g, jsonify, render_template, request, session
from flask_login import current_user

from app.config import CONFIGS
from app.extensions import babel, csrf, db, limiter, login_manager, migrate, select_locale

load_dotenv()


class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {"ts": self.formatTime(record), "level": record.levelname, "logger": record.name,
                   "msg": record.getMessage()}
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _configure_logging(app):
    os.makedirs(app.config["LOG_FOLDER"], exist_ok=True)
    if app.testing:
        return
    handler = RotatingFileHandler(os.path.join(app.config["LOG_FOLDER"], "app.jsonl"), maxBytes=5_000_000, backupCount=5,
                                  encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    handler.setLevel(logging.INFO)
    root = logging.getLogger("apmc")
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    app.logger.addHandler(handler)


def register_blueprints(app):
    """Every package under app/blueprints exposing `bp` is registered automatically."""
    import app.blueprints as pkg

    for mod in sorted(pkgutil.iter_modules(pkg.__path__), key=lambda m: m.name):
        module = importlib.import_module(f"app.blueprints.{mod.name}")
        bp = getattr(module, "bp", None)
        if bp is not None:
            app.register_blueprint(bp)
    from app.api.v1 import api_bp

    csrf.exempt(api_bp)
    app.register_blueprint(api_bp)


def create_app(config_name=None):
    config_name = config_name or os.environ.get("FLASK_ENV", "development")
    app = Flask(__name__, instance_relative_config=True,
                instance_path=os.path.join(os.path.dirname(os.path.dirname(__file__)), "instance"))
    app.config.from_object(CONFIGS.get(config_name, CONFIGS["development"]))
    os.makedirs(app.instance_path, exist_ok=True)
    for key in ("UPLOAD_FOLDER", "BACKUP_FOLDER", "QR_FOLDER"):
        os.makedirs(app.config[key], exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db, render_as_batch=True)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message_category = "warning"
    csrf.init_app(app)
    limiter.init_app(app)
    babel.init_app(app, locale_selector=select_locale)
    _configure_logging(app)

    from app import models  # noqa: F401
    from app.models.identity import User, UserSession

    @login_manager.user_loader
    def load_user(user_id):
        user = db.session.get(User, int(user_id))
        if user is None:
            return None
        skey = session.get("sid")
        if skey:
            us = UserSession.query.filter_by(session_key=skey).first()
            if us is None or us.revoked_at is not None:
                return None
            g.user_session = us
        return user

    register_blueprints(app)
    _register_template_helpers(app)
    _register_error_handlers(app)
    _register_security_headers(app)

    from app.cli import register_cli

    register_cli(app)

    if app.config.get("SCHEDULER_ENABLED") and not app.testing:
        from app.jobs.scheduler import start_scheduler

        start_scheduler(app)
    return app


def _register_template_helpers(app):
    from flask_babel import get_locale

    from app.utils.permissions import Role

    @app.context_processor
    def inject_globals():
        unread = 0
        if current_user.is_authenticated:
            from app.services.notification_service import unread_count

            try:
                unread = unread_count(current_user.id)
            except Exception:  # noqa: BLE001
                unread = 0
        return {"Role": Role, "app_name": app.config["APP_NAME"], "app_short_name": app.config["APP_SHORT_NAME"],
                "app_version": app.config["APP_VERSION"], "languages": app.config["LANGUAGES"],
                "current_locale": str(get_locale()), "unread_notifications": unread}

    from app.utils.nav import build_nav

    app.jinja_env.globals["build_nav"] = build_nav

    def asset_url(filename):
        """Static URL versioned by file mtime so browsers/service worker never serve a stale CSS/JS."""
        import os

        from flask import url_for

        try:
            v = int(os.path.getmtime(os.path.join(app.static_folder, filename)))
        except OSError:
            v = 0
        return url_for("static", filename=filename, v=v)

    app.jinja_env.globals["asset_url"] = asset_url
    app.jinja_env.globals["has_endpoint"] = lambda ep: ep in app.view_functions

    def safe_url(endpoint, **values):
        from flask import url_for

        if endpoint not in app.view_functions:
            return "#"
        try:
            return url_for(endpoint, **values)
        except Exception:  # noqa: BLE001
            return "#"

    app.jinja_env.globals["safe_url"] = safe_url

    @app.template_filter("opts")
    def opts(items, value="id", label=None):
        """[(value, label)] for <select> options from model rows: rows|opts or rows|opts('id','name')."""
        out = []
        for it in items or []:
            v = getattr(it, value)
            lab = getattr(it, label) if label else str(it)
            out.append((v, lab))
        return out

    @app.template_filter("labeled")
    def labeled(codes, labels):
        """['A','B']|labeled({'A':'Alpha'}) -> [('A','Alpha'), ('B','B')]"""
        return [(c, labels.get(c, c)) for c in codes or []]

    @app.template_filter("inr")
    def inr(value):
        if value is None or value == "":
            return "-"
        v = float(value)
        neg = v < 0
        s = f"{abs(v):.2f}"
        whole, frac = s.split(".")
        if len(whole) > 3:
            head, tail = whole[:-3], whole[-3:]
            parts = []
            while len(head) > 2:
                parts.insert(0, head[-2:])
                head = head[:-2]
            if head:
                parts.insert(0, head)
            whole = ",".join(parts) + "," + tail
        return ("-" if neg else "") + "₹" + whole + "." + frac

    @app.template_filter("dt")
    def dt(value, fmt="%d-%m-%Y %H:%M"):
        if not value:
            return "-"
        try:
            return value.strftime(fmt)
        except AttributeError:
            return str(value)

    @app.template_filter("d")
    def d(value):
        return dt(value, "%d-%m-%Y")

    @app.template_filter("status_class")
    def status_class(value):
        v = (value or "").upper()
        if v in ("APPROVED", "VERIFIED", "ACTIVE", "SUCCESS", "PAID", "COMPLETED", "DELIVERED", "PASS", "VALID",
                 "CONFIRMED", "SETTLED", "CLOSED", "RESOLVED", "FINAL", "HELD", "RELEASED", "LIVE", "WON", "DONE",
                 "RECEIVED", "AVAILABLE"):
            return "ok"
        if v in ("REJECTED", "FAILED", "REVOKED", "BLACKLISTED", "SUSPENDED", "CANCELLED", "FAIL", "INVALID",
                 "MISMATCH", "CRITICAL", "HIGH", "DISPUTED", "DISCREPANCY", "NOT_FOUND", "NO_SALE", "EXPIRED", "LOST",
                 "OUTBID", "ON_HOLD", "ESCALATED"):
            return "bad"
        if v in ("PENDING", "SUBMITTED", "DRAFT", "SCHEDULED", "OPEN", "UNDER_REVIEW", "AWAITING_FARMER",
                 "AWAITING_APMC", "PAYMENT_PENDING", "ASSIGNED", "MEDIUM", "PROCESSING", "INITIATED", "IN_TRANSIT",
                 "INSPECTION_SCHEDULED", "INVESTIGATING", "HEARING", "APPEALED", "ISSUED", "REGISTERED"):
            return "warn"
        return "info"


def _register_error_handlers(app):
    from app.services.errors import ServiceError

    def wants_json():
        return request.path.startswith("/api/") or request.accept_mimetypes.best == "application/json"

    @app.errorhandler(ServiceError)
    def service_error(e):
        db.session.rollback()
        if wants_json():
            return jsonify({"error": e.code, "message": e.message, "details": e.details}), e.status_code
        return render_template("errors/error.html", code=e.status_code, message=e.message), e.status_code

    for code, msg in ((400, "Bad request"), (403, "You do not have permission to access this page."),
                      (404, "The page you are looking for was not found."), (413, "Uploaded file is too large."),
                      (429, "Too many requests. Please slow down."), (500, "An unexpected error occurred.")):
        def handler(e, code=code, msg=msg):
            if code == 500:
                db.session.rollback()
                app.logger.exception("Unhandled error")
            if code == 403 and current_user.is_authenticated:
                try:
                    from app.services import audit_service

                    audit_service.log("access_denied", "SECURITY", entity_type="route", entity_id=request.path[:60],
                                      result="DENIED")
                    db.session.commit()
                except Exception:  # noqa: BLE001
                    db.session.rollback()
            if wants_json():
                return jsonify({"error": code, "message": msg}), code
            return render_template("errors/error.html", code=code, message=msg), code

        app.register_error_handler(code, handler)


def _register_security_headers(app):
    @app.after_request
    def headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Permissions-Policy", "geolocation=(self), camera=(self)")
        return resp

    @app.before_request
    def touch_session():
        us = getattr(g, "user_session", None)
        if us is not None and current_user.is_authenticated:
            from app.utils.helpers import utcnow

            now = utcnow()
            if us.last_seen_at is None or (now - us.last_seen_at).total_seconds() > 300:
                us.last_seen_at = now
                db.session.commit()

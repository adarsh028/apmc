"""Module 19 (UI) - in-app inbox, delivery log, preferences, templates."""
from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Notification, NotificationPreference, NotificationTemplate
from app.services import audit_service, notification_service
from app.services.errors import ValidationError
from app.utils.helpers import paginate, utcnow
from app.utils.permissions import Role, permission_required
from app.utils.web import get_or_404, run

bp = Blueprint("notifications", __name__, url_prefix="/notifications")
CHANNELS = notification_service.CHANNELS


@bp.get("/")
@login_required
def index():
    tab = request.args.get("tab", "inbox")
    if tab == "log":
        if current_user.role not in Role.STAFF:
            abort(403)
        q = Notification.query
        for f in ("channel", "status", "event"):
            if request.args.get(f):
                q = q.filter(getattr(Notification, f) == request.args[f])
        page = paginate(q, [Notification.title, Notification.recipient, Notification.event],
                        {"created": Notification.created_at, "status": Notification.status}, Notification.id.desc())
        stats = dict(db.session.query(Notification.status, db.func.count(Notification.id))
                     .group_by(Notification.status).all())
        return render_template("notifications/index.html", tab=tab, page=page, stats=stats, channels=CHANNELS,
                               events=sorted(notification_service.DEFAULT_TEMPLATES))
    q = Notification.query.filter_by(user_id=current_user.id, channel="IN_APP")
    if request.args.get("unread") == "1":
        q = q.filter(Notification.read_at.is_(None))
    page = paginate(q, [Notification.title, Notification.body], {"created": Notification.created_at},
                    Notification.id.desc())
    return render_template("notifications/index.html", tab=tab, page=page, stats=None, channels=CHANNELS, events=[])


@bp.get("/<int:nid>/open")
@login_required
def open_(nid):
    n = get_or_404(Notification, nid)
    if n.user_id != current_user.id:
        abort(403)
    if n.read_at is None:
        n.read_at = utcnow()
        n.status = "READ"
        db.session.commit()
    link = n.link or url_for("notifications.index")
    return redirect(link if link.startswith("/") else url_for("notifications.index"))


@bp.post("/read")
@login_required
def mark_read():
    ids = request.form.getlist("ids", type=int)
    q = Notification.query.filter(Notification.user_id == current_user.id, Notification.read_at.is_(None))
    if ids and not request.form.get("all"):
        q = q.filter(Notification.id.in_(ids))
    n = 0
    for row in q:
        row.read_at, row.status = utcnow(), "READ"
        n += 1
    db.session.commit()
    from flask import flash

    flash(f"{n} notification(s) marked as read.", "success")
    return redirect(request.referrer or url_for("notifications.index"))


@bp.post("/retry")
@login_required
@permission_required("admin.system", "payment.manage", "compliance.manage")
def retry():
    nid = request.form.get("id", type=int)

    def do():
        if nid:
            n = get_or_404(Notification, nid)
            notification_service.deliver(n)
            return 1
        return notification_service.retry_failed(max_attempts=5)

    _, resp, _ = run(do, lambda c: f"{c} notification(s) retried.", url_for("notifications.index", tab="log"))
    return resp


@bp.route("/preferences", methods=["GET", "POST"])
@login_required
def preferences():
    events = sorted(notification_service.DEFAULT_TEMPLATES)
    if request.method == "POST":
        def save():
            NotificationPreference.query.filter_by(user_id=current_user.id).delete()
            for ch in CHANNELS:
                if ch == "IN_APP":
                    continue
                master = request.form.get(f"{ch}__*") == "1"
                db.session.add(NotificationPreference(user_id=current_user.id, channel=ch, event="*", enabled=master))
                for ev in events:
                    on = request.form.get(f"{ch}__{ev}") == "1"
                    if on != master:
                        db.session.add(NotificationPreference(user_id=current_user.id, channel=ch, event=ev, enabled=on))
            audit_service.log("notification_preferences_saved", "RECORD", current_user)

        _, resp, _ = run(save, "Preferences saved. Security OTPs are always delivered.",
                         url_for("notifications.preferences"))
        return resp
    prefs = {(p.channel, p.event): p.enabled for p in NotificationPreference.query.filter_by(user_id=current_user.id)}

    def enabled(ch, ev):
        if (ch, ev) in prefs:
            return prefs[(ch, ev)]
        return prefs.get((ch, "*"), True)

    return render_template("notifications/preferences.html", events=events, channels=[c for c in CHANNELS if c != "IN_APP"],
                           enabled=enabled, templates=notification_service.DEFAULT_TEMPLATES)


@bp.route("/templates", methods=["GET", "POST"])
@login_required
@permission_required("admin.system")
def templates():
    if request.method == "POST":
        def save():
            event, channel, lang = request.form.get("event"), request.form.get("channel"), request.form.get("lang")
            if event not in notification_service.DEFAULT_TEMPLATES:
                raise ValidationError("Unknown event")
            if channel not in CHANNELS or lang not in ("en", "hi", "mr"):
                raise ValidationError("Invalid channel or language")
            subject, body = (request.form.get("subject") or "").strip(), (request.form.get("body") or "").strip()
            if not subject or not body:
                raise ValidationError("Subject and body are required")
            try:
                body.format_map(notification_service._SafeDict())
                subject.format_map(notification_service._SafeDict())
            except (ValueError, IndexError) as exc:
                raise ValidationError(f"Template syntax error: {exc}") from exc
            t = NotificationTemplate.query.filter_by(event=event, channel=channel, lang=lang).first()
            if t is None:
                t = NotificationTemplate(event=event, channel=channel, lang=lang, subject=subject, body=body)
                db.session.add(t)
            t.subject, t.body = subject, body
            t.active = request.form.get("active") == "1"
            db.session.flush()
            audit_service.log("notification_template_saved", "SYSTEM", t, remarks=f"{event}/{channel}/{lang}")

        _, resp, _ = run(save, "Template saved.", url_for("notifications.templates", event=request.form.get("event")))
        return resp
    sel = request.args.get("event")
    rows = NotificationTemplate.query.order_by(NotificationTemplate.event, NotificationTemplate.channel,
                                               NotificationTemplate.lang).all()
    return render_template("notifications/templates.html", rows=rows, defaults=notification_service.DEFAULT_TEMPLATES,
                           sel=sel, channels=CHANNELS)


@bp.post("/templates/<int:tid>/delete")
@login_required
@permission_required("admin.system")
def delete_template(tid):
    t = get_or_404(NotificationTemplate, tid)

    def do():
        audit_service.log("notification_template_deleted", "SYSTEM", t)
        db.session.delete(t)

    _, resp, _ = run(do, "Template removed (built-in default will be used).", url_for("notifications.templates"))
    return resp

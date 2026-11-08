"""Module 19 - Notification and Communication."""
import logging

from app.extensions import db
from app.integrations import get_adapter, log_call
from app.models.governance import Notification, NotificationPreference, NotificationTemplate
from app.models.identity import User
from app.utils.helpers import utcnow

log = logging.getLogger("apmc.notify")

CHANNELS = ["IN_APP", "SMS", "EMAIL", "PUSH"]

# Built-in templates (en). Admin can override / translate via NotificationTemplate rows.
DEFAULT_TEMPLATES = {
    "account.registered": ("Welcome to APMC e-Seal", "Hello {name}, your {role} account has been created. Complete your profile and KYC to start."),
    "account.approved": ("Registration approved", "Your {entity} registration {code} has been approved by {apmc}."),
    "account.rejected": ("Registration rejected", "Your {entity} registration {code} was rejected: {reason}"),
    "account.suspended": ("Account suspended", "Your {entity} {code} has been {status}: {reason}"),
    "auth.otp": ("Your OTP", "Your APMC e-Seal OTP is {otp}. Valid for {minutes} minutes. Do not share it."),
    "auth.locked": ("Account locked", "Your account was locked after repeated failed logins. Try again after {minutes} minutes."),
    "kyc.result": ("KYC {status}", "Your {id_type} verification ({masked}) is {status}. {message}"),
    "lot.submitted": ("Produce lot submitted", "Lot {lot_no} ({commodity}, {qty} {unit}) submitted for APMC verification."),
    "lot.verified": ("Lot verified", "Lot {lot_no} verified by APMC. Inspection will be scheduled."),
    "lot.rejected": ("Lot rejected", "Lot {lot_no} was rejected: {reason}. You may correct and resubmit."),
    "inspection.scheduled": ("Inspection scheduled", "Inspection of lot {lot_no} scheduled on {when} ({mode})."),
    "inspection.completed": ("Inspection completed", "Lot {lot_no}: net {net} {unit}, grade {grade}, result {result}."),
    "seal.generated": ("Digital seal generated", "Seal {seal_id} generated for lot {lot_no}."),
    "seal.status": ("Seal {seal_id}: {status}", "Seal {seal_id} for lot {lot_no} is now {status}. {note}"),
    "auction.scheduled": ("New auction", "Auction {auction_no}: {commodity} {qty} {unit} grade {grade}, starts {start}."),
    "auction.outbid": ("You were outbid", "Auction {auction_no}: your bid was outbid. Current price Rs {price}/{unit}."),
    "auction.won": ("You won the auction", "Auction {auction_no}: your bid Rs {price}/{unit} is the highest. Awaiting farmer and APMC approval."),
    "auction.closed_farmer": ("Auction closed - decision needed", "Auction {auction_no} for lot {lot_no} closed at Rs {price}/{unit}. Accept or reject before {deadline}."),
    "auction.no_sale": ("Auction closed without sale", "Auction {auction_no}: {reason}"),
    "auction.approval_needed": ("Auction result awaiting approval", "Auction {auction_no} accepted by farmer at Rs {price}/{unit}. APMC approval required."),
    "sale.created": ("Sale order {order_no}", "Sale order {order_no} created: {qty} {unit} at Rs {price}/{unit}. Amount payable Rs {amount}. Pay by {due}."),
    "sale.cancelled": ("Sale order cancelled", "Sale order {order_no} was cancelled: {reason}"),
    "payment.success": ("Payment received", "Payment {txn_no} of Rs {amount} received and held in escrow for order {order_no}."),
    "payment.failed": ("Payment failed", "Payment {txn_no} for order {order_no} failed: {reason}. Please retry."),
    "settlement.paid": ("Payment credited", "Rs {amount} credited to your account {account} for order {order_no}. Ref {ref}."),
    "settlement.hold": ("Settlement on hold", "Settlement for order {order_no} is on hold: {reason}"),
    "shipment.assigned": ("Transport assigned", "Shipment {shipment_no}: vehicle {vehicle}, driver {driver}. Pickup {when}."),
    "shipment.dispatched": ("Produce dispatched", "Shipment {shipment_no} (seal {seal_id}) dispatched. ETA {eta}."),
    "shipment.deviation": ("Route deviation", "Shipment {shipment_no} is {km} km off the planned route."),
    "shipment.delayed": ("Shipment delayed", "Shipment {shipment_no} is delayed. Expected {expected}."),
    "delivery.otp": ("Delivery OTP", "Delivery OTP for shipment {shipment_no} is {otp}. Share only after checking the seal and produce."),
    "delivery.completed": ("Delivered", "Shipment {shipment_no} delivered: {qty} {unit}. POD {pod_no}."),
    "delivery.discrepancy": ("Delivery discrepancy", "Discrepancy reported for shipment {shipment_no}: {details}. Grievance {grievance_no} opened."),
    "fraud.alert": ("Fraud alert {alert_no}", "{anomaly} on {entity} (risk {risk}). {description}"),
    "grievance.update": ("Grievance {grievance_no}", "Grievance {grievance_no} status: {status}. {note}"),
    "compliance.notice": ("Show-cause notice {notice_no}", "A show-cause notice has been issued: {reason}. Respond by {due}."),
    "document.expiry": ("Document expiring", "{title} expires on {expires}. Please renew and upload."),
    "report.status": ("Report {report_no}", "Report {report_no} ({title}) is now {status}."),
}

DEFAULT_CHANNELS = {
    "auth.otp": ["SMS"],
    "delivery.otp": ["SMS", "IN_APP"],
    "settlement.paid": ["IN_APP", "SMS"],
    "payment.success": ["IN_APP", "SMS", "EMAIL"],
    "sale.created": ["IN_APP", "SMS", "EMAIL"],
    "fraud.alert": ["IN_APP", "EMAIL"],
    "auction.outbid": ["IN_APP", "PUSH"],
}


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def render(event, channel, lang, context):
    tpl = (NotificationTemplate.query.filter_by(event=event, channel=channel, lang=lang, active=True).first()
           or NotificationTemplate.query.filter_by(event=event, channel=channel, lang="en", active=True).first()
           or NotificationTemplate.query.filter_by(event=event, channel="IN_APP", lang=lang, active=True).first())
    if tpl:
        subject, body = tpl.subject, tpl.body
    else:
        subject, body = DEFAULT_TEMPLATES.get(event, (event, "{message}"))
    ctx = _SafeDict({k: ("" if v is None else v) for k, v in (context or {}).items()})
    return subject.format_map(ctx), body.format_map(ctx)


def channel_enabled(user, channel, event):
    prefs = NotificationPreference.query.filter_by(user_id=user.id, channel=channel).all()
    specific = next((p for p in prefs if p.event == event), None)
    if specific is not None:
        return specific.enabled
    wildcard = next((p for p in prefs if p.event == "*"), None)
    return True if wildcard is None else wildcard.enabled


def _adapter_for(channel):
    return {"SMS": "sms", "EMAIL": "email", "PUSH": "push"}.get(channel)


def deliver(n: Notification):
    kind = _adapter_for(n.channel)
    n.attempts = (n.attempts or 0) + 1
    if kind is None:  # in-app
        n.status, n.sent_at, n.delivered_at = "DELIVERED", utcnow(), utcnow()
        return n
    adapter = get_adapter(kind)
    try:
        res = log_call(kind, "send", adapter.name, lambda: adapter.send(n.recipient, n.title, n.body), n.event)
    except Exception as exc:  # noqa: BLE001
        n.status, n.error = "FAILED", str(exc)[:255]
        return n
    n.provider = adapter.name
    if res.ok:
        n.status = "DELIVERED" if res.delivered else "SENT"
        n.provider_ref = res.provider_ref
        n.sent_at = utcnow()
        n.delivered_at = utcnow() if res.delivered else None
        n.error = None
    else:
        n.status, n.error = "FAILED", res.error
    return n


def notify(users, event, context=None, link=None, channels=None, force=False):
    """Send `event` to each user over the configured channels; returns created Notification rows."""
    if users is None:
        return []
    if isinstance(users, (User, int)):
        users = [users]
    created = []
    for u in users:
        if isinstance(u, int):
            u = db.session.get(User, u)
        if u is None:
            continue
        chans = channels or DEFAULT_CHANNELS.get(event, ["IN_APP"])
        for ch in chans:
            if not force and ch != "IN_APP" and not channel_enabled(u, ch, event):
                continue
            title, body = render(event, ch, u.preferred_lang or "en", context)
            recipient = {"SMS": u.phone, "EMAIL": u.email, "PUSH": str(u.id)}.get(ch)
            n = Notification(user_id=u.id, recipient=recipient, channel=ch, event=event, title=title[:200],
                             body=body, link=link, created_at=utcnow())
            db.session.add(n)
            deliver(n)
            created.append(n)
    db.session.flush()
    return created


def send_sms_direct(phone, event, context):
    """For recipients that are not users (e.g. delivery receiver)."""
    title, body = render(event, "SMS", "en", context)
    n = Notification(user_id=None, recipient=phone, channel="SMS", event=event, title=title[:200], body=body,
                     created_at=utcnow())
    db.session.add(n)
    deliver(n)
    db.session.flush()
    return n


def notify_role(role, event, context=None, link=None, apmc_id=None, channels=None):
    q = User.query.filter_by(role=role, is_active_flag=True)
    if apmc_id:
        q = q.filter((User.apmc_id == apmc_id) | (User.apmc_id.is_(None)))
    return notify(q.all(), event, context, link, channels)


def retry_failed(max_attempts=3):
    rows = Notification.query.filter(Notification.status == "FAILED", Notification.attempts < max_attempts).all()
    for n in rows:
        deliver(n)
    return len(rows)


def unread_count(user_id):
    return Notification.query.filter(Notification.user_id == user_id, Notification.channel == "IN_APP",
                                     Notification.read_at.is_(None)).count()

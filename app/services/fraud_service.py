"""Module 17 - AI-based Fraud and Anomaly Detection.

Hooks are called from the business services at the moment an event happens (seal scan, bid,
payment, GPS point, delivery, login). A scheduled sweep covers cross-entity checks.
"""
from datetime import timedelta

from flask import current_app

from app.extensions import db
from app.integrations import get_adapter
from app.models.governance import FraudAlert, RiskScore
from app.services import settings_service
from app.utils.crypto import sha256_hex
from app.utils.helpers import utcnow
from app.utils.ids import next_id

ANOMALY_TYPES = {
    "DUPLICATE_SEAL": "Duplicate digital seal",
    "SEAL_MISMATCH": "Seal and produce mismatch",
    "ABNORMAL_BIDDING": "Abnormal bidding",
    "SHILL_BIDDING": "Suspected shill bidding",
    "BID_SNIPING": "Repeated last-second bidding",
    "UNUSUAL_PRICE": "Unusual price pattern",
    "SUSPICIOUS_PAYMENT": "Suspicious payment",
    "ROUTE_DEVIATION": "Route deviation",
    "REPEATED_DELIVERY_SCAN": "Repeated delivery scan",
    "QUANTITY_MISMATCH": "Delivered quantity mismatch",
    "MULTI_LOGIN": "Multiple-login anomaly",
    "UNAUTHORIZED_CHANGE": "Unauthorized data modification",
    "EXPIRED_DOCUMENTS": "Expired driver or vehicle documents",
}

ACTIONS = {
    "DUPLICATE_SEAL": "Suspend seal, physically verify consignment, check for counterfeit labels",
    "SEAL_MISMATCH": "Hold consignment at gate; re-inspect produce against sealed record",
    "ABNORMAL_BIDDING": "Review bid history; contact bidder; consider voiding bid",
    "SHILL_BIDDING": "Investigate relationship between bidder and seller; void bids if confirmed",
    "BID_SNIPING": "Monitor bidder; anti-snipe extension already applied",
    "UNUSUAL_PRICE": "Verify price with market rates before approving result",
    "SUSPICIOUS_PAYMENT": "Hold settlement; reconcile with bank statement",
    "ROUTE_DEVIATION": "Call driver; verify seal at next checkpoint",
    "REPEATED_DELIVERY_SCAN": "Verify receiver identity and physical seal",
    "QUANTITY_MISMATCH": "Hold settlement; open quantity dispute",
    "MULTI_LOGIN": "Force password reset / MFA; verify account ownership",
    "UNAUTHORIZED_CHANGE": "Freeze affected records; run full audit; escalate to administrator",
    "EXPIRED_DOCUMENTS": "Block assignment until documents renewed",
}


def model():
    return get_adapter("anomaly")


def severity_for(risk):
    return "CRITICAL" if risk >= 90 else "HIGH" if risk >= 70 else "MEDIUM" if risk >= 40 else "LOW"


def raise_alert(anomaly_type, entity_type, entity_id, entity_ref, score, description=None, evidence=None,
                apmc_id=None, dedupe_key=None, notify=True):
    """Create (or refresh) an alert. Same fingerprint while open -> no duplicate."""
    fp = sha256_hex(f"{anomaly_type}|{entity_type}|{entity_id}|{dedupe_key or ''}")
    existing = FraudAlert.query.filter(FraudAlert.fingerprint == fp,
                                       FraudAlert.status.in_(["OPEN", "UNDER_REVIEW", "ESCALATED"])).first()
    m = model()
    if existing:
        existing.risk_score = max(existing.risk_score, score.risk)
        existing.severity = severity_for(existing.risk_score)
        ev = dict(existing.evidence or {})
        ev.setdefault("occurrences", 1)
        ev["occurrences"] += 1
        ev["last"] = utcnow().isoformat()
        existing.evidence = ev
        return existing
    alert = FraudAlert(
        alert_no=next_id("alert", utcnow().strftime("%Y")),
        apmc_id=apmc_id, entity_type=entity_type, entity_id=entity_id, entity_ref=entity_ref,
        anomaly_type=anomaly_type, risk_score=score.risk, severity=severity_for(score.risk),
        detection_method=score.method, model_version=m.MODEL_VERSION,
        description=(description or "; ".join(score.reasons) or ANOMALY_TYPES.get(anomaly_type, anomaly_type))[:500],
        evidence={"reasons": score.reasons, "features": score.features, **(evidence or {})},
        recommended_action=ACTIONS.get(anomaly_type), fingerprint=fp,
    )
    db.session.add(alert)
    db.session.flush()
    bump_risk(entity_type, entity_id, score.risk, anomaly_type)
    if notify:
        from app.services import notification_service
        from app.utils.permissions import Role

        notification_service.notify_role(Role.APMC_OFFICER, "fraud.alert", {
            "alert_no": alert.alert_no, "anomaly": ANOMALY_TYPES.get(anomaly_type, anomaly_type),
            "entity": f"{entity_type} {entity_ref}", "risk": alert.risk_score, "description": alert.description,
        }, link=f"/fraud/alerts/{alert.id}", apmc_id=apmc_id)
    return alert


def bump_risk(entity_type, entity_id, risk, factor):
    rs = RiskScore.query.filter_by(entity_type=entity_type, entity_id=entity_id).first()
    if rs is None:
        rs = RiskScore(entity_type=entity_type, entity_id=entity_id, score=0, factors={})
        db.session.add(rs)
    factors = dict(rs.factors or {})
    factors[factor] = max(factors.get(factor, 0), risk)
    # combine independent risks: 1 - prod(1 - r)
    p = 1.0
    for r in factors.values():
        p *= 1 - r / 100
    rs.score = int(round((1 - p) * 100))
    rs.factors = factors
    rs.model_version = model().MODEL_VERSION
    rs.updated_at = utcnow()


def risk_of(entity_type, entity_id):
    rs = RiskScore.query.filter_by(entity_type=entity_type, entity_id=entity_id).first()
    return rs.score if rs else 0


def open_critical_alerts(entity_type, entity_id):
    return FraudAlert.query.filter(FraudAlert.entity_type == entity_type, FraudAlert.entity_id == entity_id,
                                   FraudAlert.status.in_(["OPEN", "UNDER_REVIEW", "ESCALATED", "CONFIRMED"]),
                                   FraudAlert.severity == "CRITICAL").all()


# ======================================================================= hooks
def on_seal_scan(seal, scan):
    from app.models.seal import SealScan
    from app.utils.geo import haversine_km

    if seal is None:
        return
    m = model()
    if scan.result == "MISMATCH":
        raise_alert("SEAL_MISMATCH", "seal", seal.id, seal.seal_id, m.score_hash_mismatch(),
                    evidence={"scan_id": scan.id, "presented": scan.hash_presented}, apmc_id=seal.apmc_id,
                    dedupe_key=scan.hash_presented)
    if scan.lat is None:
        return
    max_km = float(settings_service.get("fraud.duplicate_scan_km"))
    window = float(settings_service.get("fraud.duplicate_scan_minutes"))
    since = scan.created_at - timedelta(minutes=max(window, 120))
    q = SealScan.query.filter(SealScan.seal_id == seal.id, SealScan.id != scan.id, SealScan.lat.isnot(None),
                              SealScan.created_at >= since)
    if scan.shipment_id:
        # movement within one tracked shipment is covered by GPS/route-deviation rules
        q = q.filter((SealScan.shipment_id.is_(None)) | (SealScan.shipment_id != scan.shipment_id))
    prev = q.order_by(SealScan.id.desc()).first()
    if prev:
        km = haversine_km(prev.lat, prev.lng, scan.lat, scan.lng)
        minutes = (scan.created_at - prev.created_at).total_seconds() / 60
        s = m.score_duplicate_scan(km, minutes, max_km, window)
        if s.flagged:
            alert = raise_alert("DUPLICATE_SEAL", "seal", seal.id, seal.seal_id, s,
                                evidence={"scan_ids": [prev.id, scan.id]}, apmc_id=seal.apmc_id)
            _maybe_auto_suspend(seal, alert)
    if scan.scan_type == "DELIVERY":
        n = SealScan.query.filter_by(seal_id=seal.id, scan_type="DELIVERY").count()
        if n >= 3:
            from app.integrations.anomaly.rules import Score

            raise_alert("REPEATED_DELIVERY_SCAN", "seal", seal.id, seal.seal_id,
                        Score(50 + 5 * n, True, [f"{n} delivery scans recorded"]), apmc_id=seal.apmc_id)


def _maybe_auto_suspend(seal, alert):
    from app.models.seal import SealStatus
    from app.services import lifecycle

    threshold = int(settings_service.get("fraud.auto_suspend_risk"))
    if alert.risk_score >= threshold and seal.status not in (SealStatus.SUSPENDED, SealStatus.REVOKED,
                                                             SealStatus.COMPLETED):
        try:
            lifecycle.transition(seal, SealStatus.SUSPENDED, None,
                                 note=f"Auto-suspended by fraud engine ({alert.alert_no})", system=True)
            alert.action_taken = "Seal auto-suspended"
        except Exception:  # noqa: BLE001 - never block the triggering action
            current_app.logger.exception("auto-suspend failed")


def on_bid(auction, bid, prev_price):
    from app.models.auction import Auction, Bid

    m = model()
    s = m.score_bid_jump(float(bid.amount), float(prev_price or 0), float(auction.opening_price))
    if s.flagged:
        raise_alert("ABNORMAL_BIDDING", "bid", bid.id, f"{auction.auction_no}/bid{bid.id}", s,
                    evidence={"auction": auction.auction_no, "buyer": bid.buyer_id}, apmc_id=auction.apmc_id)
    # shill: bidder IP equals farmer's last login IP
    farmer_user = auction.lot.farmer.user
    shared = bool(farmer_user and bid.ip and farmer_user.last_login_ip == bid.ip)
    total_bids = Bid.query.filter_by(buyer_id=bid.buyer_id).count()
    wins = Bid.query.filter_by(buyer_id=bid.buyer_id, status="WON").count()
    s2 = m.score_shill_pattern(shared, (wins / total_bids) if total_bids else 0, total_bids - wins)
    if s2.flagged:
        raise_alert("SHILL_BIDDING", "buyer", bid.buyer_id, bid.buyer.buyer_code, s2,
                    evidence={"auction": auction.auction_no}, apmc_id=auction.apmc_id, dedupe_key=auction.auction_no)
    secs_left = (auction.end_at - bid.created_at).total_seconds()
    if secs_left <= 5:
        recent = (Bid.query.join(Auction, Bid.auction_id == Auction.id).filter(Bid.buyer_id == bid.buyer_id,
                                                 Bid.created_at >= utcnow() - timedelta(days=7)).all())
        snipes = sum(1 for b in recent if (b.auction.end_at - b.created_at).total_seconds() <= 5)
        s3 = m.score_sniping(secs_left, snipes)
        if s3.flagged:
            raise_alert("BID_SNIPING", "buyer", bid.buyer_id, bid.buyer.buyer_code, s3, apmc_id=auction.apmc_id)


def on_auction_closed(auction):
    """Unusual price vs. accepted prices for same commodity in last 90 days."""
    from app.models.sale import SaleOrder

    hb = auction.winning_bid
    if not hb:
        return
    hist = [float(x.unit_price) for x in SaleOrder.query.filter(
        SaleOrder.commodity_id == auction.lot.commodity_id,
        SaleOrder.created_at >= utcnow() - timedelta(days=90)).limit(500)]
    s = model().score_price(float(hb.amount), hist)
    if s.flagged:
        raise_alert("UNUSUAL_PRICE", "auction", auction.id, auction.auction_no, s, apmc_id=auction.apmc_id)


def on_payment(payment, due_amount):
    s = model().score_payment(float(payment.amount), float(due_amount), payment.attempts - 1 if
                              payment.status == "SUCCESS" else payment.attempts)
    if s.flagged:
        raise_alert("SUSPICIOUS_PAYMENT", "payment", payment.id, payment.txn_no, s,
                    apmc_id=payment.order.apmc_id if payment.order else None)
        return True
    return False


def on_tracking_point(shipment, point, consecutive):
    threshold = float(settings_service.get("logistics.route_deviation_km"))
    s = model().score_route(point.deviation_km or 0, threshold, consecutive)
    if s.flagged:
        return raise_alert("ROUTE_DEVIATION", "shipment", shipment.id, shipment.shipment_no, s,
                           evidence={"lat": point.lat, "lng": point.lng}, apmc_id=shipment.order.apmc_id)
    return None


def on_delivery(delivery, sealed_qty, tolerance):
    s = model().score_quantity_mismatch(float(sealed_qty), float(delivery.delivered_qty or 0), tolerance)
    if s.flagged:
        raise_alert("QUANTITY_MISMATCH", "shipment", delivery.shipment_id, delivery.shipment.shipment_no, s,
                    apmc_id=delivery.order.apmc_id)
        return True
    return False


def on_expired_documents(entity_type, entity_id, ref, issues, apmc_id=None):
    from app.integrations.anomaly.rules import Score

    raise_alert("EXPIRED_DOCUMENTS", entity_type, entity_id, ref,
                Score(45, True, [f"attempted use with: {', '.join(issues)}"]), apmc_id=apmc_id,
                dedupe_key=",".join(issues), notify=False)


def on_login(user, ip):
    from app.models.admin import AuditLog

    since24 = utcnow() - timedelta(hours=24)
    since1 = utcnow() - timedelta(hours=1)
    users_same_ip = (db.session.query(db.func.count(db.distinct(AuditLog.user_id)))
                     .filter(AuditLog.action == "login", AuditLog.ip == ip, AuditLog.created_at >= since24).scalar())
    ips_user = (db.session.query(db.func.count(db.distinct(AuditLog.ip)))
                .filter(AuditLog.action == "login", AuditLog.user_id == user.id, AuditLog.created_at >= since1).scalar())
    s = model().score_multi_login(users_same_ip or 0, ips_user or 0)
    if s.flagged and ip not in ("127.0.0.1", "::1", None):
        raise_alert("MULTI_LOGIN", "user", user.id, user.username, s, evidence={"ip": ip}, apmc_id=user.apmc_id,
                    dedupe_key=ip)


# ======================================================================= sweep
def sweep():
    """Scheduled cross-entity scan: integrity of audit/ledger + expiring documents in active use."""
    from app.services import audit_service, ledger_service

    audit_ok, _, broken = audit_service.verify_chain()
    ledger = ledger_service.verify_chain()
    s = model().score_unauthorized_change(audit_ok, ledger["ok"])
    created = 0
    if s.flagged:
        raise_alert("UNAUTHORIZED_CHANGE", "system", 0, "integrity", s,
                    evidence={"audit_broken_at": broken, "ledger_problems": ledger["problems"][:20]})
        created += 1
    return {"audit_ok": audit_ok, "ledger_ok": ledger["ok"], "alerts": created}


# ======================================================================= review workflow
REVIEW_TRANSITIONS = {
    "OPEN": ["UNDER_REVIEW", "DISMISSED", "ESCALATED", "CONFIRMED"],
    "UNDER_REVIEW": ["CONFIRMED", "DISMISSED", "ESCALATED"],
    "ESCALATED": ["CONFIRMED", "DISMISSED"],
    "CONFIRMED": [],
    "DISMISSED": [],
}


def review(alert, new_status, user, notes=None, action_taken=None):
    from app.services import audit_service
    from app.services.errors import ValidationError

    if new_status not in REVIEW_TRANSITIONS.get(alert.status, []):
        raise ValidationError(f"Cannot move alert from {alert.status} to {new_status}")
    if new_status in ("CONFIRMED", "DISMISSED") and not notes:
        raise ValidationError("Decision notes are required to close an alert")
    old = alert.status
    alert.status = new_status
    if new_status == "UNDER_REVIEW":
        alert.assigned_to_id = alert.assigned_to_id or user.id
    if new_status in ("CONFIRMED", "DISMISSED"):
        alert.reviewed_by_id = user.id
        alert.decision = "FRAUD_CONFIRMED" if new_status == "CONFIRMED" else "FALSE_POSITIVE"
        alert.closed_at = utcnow()
        if new_status == "DISMISSED":
            # reduce the entity risk contribution
            rs = RiskScore.query.filter_by(entity_type=alert.entity_type, entity_id=alert.entity_id).first()
            if rs and rs.factors and alert.anomaly_type in rs.factors:
                f = dict(rs.factors)
                f.pop(alert.anomaly_type)
                rs.factors = f
                p = 1.0
                for r in f.values():
                    p *= 1 - r / 100
                rs.score = int(round((1 - p) * 100))
    if notes:
        alert.decision_notes = ((alert.decision_notes + "\n") if alert.decision_notes else "") + \
            f"[{utcnow():%Y-%m-%d %H:%M}] {user.username}: {notes}"
    if action_taken:
        alert.action_taken = action_taken
    audit_service.log("fraud_alert_review", "APPROVAL", alert, changes=[f"{old}->{new_status}"], remarks=notes)
    return alert

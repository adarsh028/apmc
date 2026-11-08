"""Role dashboards: KPIs, worklists and chart series."""
from datetime import timedelta

from sqlalchemy import func

from app.extensions import db
from app.models import (
    Auction,
    Bid,
    Buyer,
    Delivery,
    Farmer,
    FraudAlert,
    Grievance,
    Inspection,
    InspectionSchedule,
    Payment,
    ProduceLot,
    SaleOrder,
    Seal,
    Settlement,
    Shipment,
    Transporter,
)
from app.models.auction import AuctionStatus
from app.utils.helpers import utcnow


def _scope(q, col, apmc_id):
    return q.filter(col == apmc_id) if apmc_id else q


def staff(user):
    apmc_id = user.apmc_id if user.role != "admin" else None
    today = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    lots = _scope(ProduceLot.query, ProduceLot.apmc_id, apmc_id)
    seals = _scope(Seal.query, Seal.apmc_id, apmc_id)
    orders = _scope(SaleOrder.query, SaleOrder.apmc_id, apmc_id)
    k = {
        "farmers_today": _scope(Farmer.query, Farmer.apmc_id, apmc_id).filter(Farmer.created_at >= today).count(),
        "farmers_pending": _scope(Farmer.query, Farmer.apmc_id, apmc_id).filter_by(status="PENDING").count(),
        "buyers_pending": _scope(Buyer.query, Buyer.apmc_id, apmc_id).filter_by(status="PENDING").count(),
        "transporters_pending": _scope(Transporter.query, Transporter.apmc_id, apmc_id).filter_by(status="PENDING").count(),
        "lots_submitted": lots.filter_by(status="SUBMITTED").count(),
        "lots_today": lots.filter(ProduceLot.created_at >= today).count(),
        "active_seals": seals.filter(Seal.status.notin_(["COMPLETED", "REVOKED"])).count(),
        "seals_today": seals.filter(Seal.created_at >= today).count(),
        "live_auctions": _scope(Auction.query, Auction.apmc_id, apmc_id).filter_by(status=AuctionStatus.LIVE).count(),
        "awaiting_apmc": _scope(Auction.query, Auction.apmc_id, apmc_id).filter_by(status=AuctionStatus.AWAITING_APMC).count(),
        "bids_today": db.session.query(func.count(Bid.id)).join(Auction, Bid.auction_id == Auction.id).filter(
            Bid.created_at >= today, *( [Auction.apmc_id == apmc_id] if apmc_id else [])).scalar(),
        "gtv_today": float(orders.filter(SaleOrder.created_at >= today).with_entities(
            func.coalesce(func.sum(SaleOrder.gross_amount), 0)).scalar() or 0),
        "gtv_30d": float(orders.filter(SaleOrder.created_at >= today - timedelta(days=30), SaleOrder.status != "CANCELLED")
                         .with_entities(func.coalesce(func.sum(SaleOrder.gross_amount), 0)).scalar() or 0),
        "payments_pending": orders.filter_by(status="PAYMENT_PENDING").count(),
        "ready_dispatch": Shipment.query.join(SaleOrder).filter(Shipment.status == "PICKUP_VERIFIED",
                                                               *([SaleOrder.apmc_id == apmc_id] if apmc_id else [])).count(),
        "in_transit": Shipment.query.join(SaleOrder).filter(Shipment.status.in_(["DISPATCHED", "IN_TRANSIT"]),
                                                           *([SaleOrder.apmc_id == apmc_id] if apmc_id else [])).count(),
        "delayed": Shipment.query.join(SaleOrder).filter(Shipment.is_delayed.is_(True),
                                                        Shipment.status.in_(["DISPATCHED", "IN_TRANSIT"]),
                                                        *([SaleOrder.apmc_id == apmc_id] if apmc_id else [])).count(),
        "open_grievances": _scope(Grievance.query, Grievance.apmc_id, apmc_id).filter(
            Grievance.status.notin_(["CLOSED", "REJECTED"])).count(),
        "open_alerts": _scope(FraudAlert.query, FraudAlert.apmc_id, apmc_id).filter(
            FraudAlert.status.in_(["OPEN", "UNDER_REVIEW", "ESCALATED"])).count(),
        "settlements_held": Settlement.query.join(SaleOrder).filter(Settlement.status.in_(["ON_HOLD", "FAILED"]),
                                                                   *([SaleOrder.apmc_id == apmc_id] if apmc_id else [])).count(),
        "inspections_pending_approval": Inspection.query.join(ProduceLot).filter(
            Inspection.status == "SUBMITTED", *([ProduceLot.apmc_id == apmc_id] if apmc_id else [])).count(),
    }
    # 14-day trend: gross value + arrivals
    days = [(today - timedelta(days=i)).date() for i in range(13, -1, -1)]
    gtv = {d: 0.0 for d in days}
    arrivals = {d: 0 for d in days}
    for o in orders.filter(SaleOrder.created_at >= today - timedelta(days=13), SaleOrder.status != "CANCELLED"):
        gtv[o.created_at.date()] = gtv.get(o.created_at.date(), 0) + float(o.gross_amount)
    for lot in lots.filter(ProduceLot.created_at >= today - timedelta(days=13)):
        arrivals[lot.created_at.date()] = arrivals.get(lot.created_at.date(), 0) + 1
    seal_status = dict(seals.with_entities(Seal.status, func.count(Seal.id)).group_by(Seal.status).all())
    commodity_vol = (orders.filter(SaleOrder.status != "CANCELLED").join(SaleOrder.commodity)
                     .with_entities(SaleOrder.commodity_id, func.sum(SaleOrder.quantity)).group_by(SaleOrder.commodity_id).all())
    from app.models import Commodity

    names = {c.id: c.name for c in Commodity.query.all()}
    return {
        "kpi": k,
        "trend": {"labels": [d.strftime("%d %b") for d in days], "gtv": [round(gtv[d], 2) for d in days],
                  "arrivals": [arrivals[d] for d in days]},
        "seal_status": seal_status,
        "commodity_volume": [(names.get(cid, cid), float(q or 0)) for cid, q in commodity_vol],
        "recent_alerts": _scope(FraudAlert.query, FraudAlert.apmc_id, apmc_id).order_by(FraudAlert.id.desc()).limit(5).all(),
        "pending_lots": lots.filter_by(status="SUBMITTED").order_by(ProduceLot.submitted_at).limit(6).all(),
        "awaiting_auctions": _scope(Auction.query, Auction.apmc_id, apmc_id).filter_by(
            status=AuctionStatus.AWAITING_APMC).limit(6).all(),
        "my_inspections": InspectionSchedule.query.filter_by(inspector_id=user.id, status="SCHEDULED")
        .order_by(InspectionSchedule.scheduled_at).limit(8).all(),
        "draft_inspections": Inspection.query.filter(Inspection.inspector_id == user.id,
                                                     Inspection.status.in_(["DRAFT", "REJECTED"])).all(),
        "sealable": lots.filter_by(status="INSPECTED").limit(8).all(),
        "to_activate": seals.filter(Seal.status.in_(["GENERATED", "VERIFIED"])).limit(8).all(),
        "listable": seals.filter_by(status="ACTIVE").limit(8).all(),
        "unpaid_orders": orders.filter_by(status="PAYMENT_PENDING").limit(8).all(),
        "held_settlements": Settlement.query.join(SaleOrder).filter(Settlement.status.in_(["ON_HOLD", "FAILED"]),
                                                                   *([SaleOrder.apmc_id == apmc_id] if apmc_id else []))
        .limit(8).all(),
        "dispatch_queue": Shipment.query.join(SaleOrder).filter(Shipment.status.in_(["CONFIRMED", "PICKUP_VERIFIED"]),
                                                               *([SaleOrder.apmc_id == apmc_id] if apmc_id else []))
        .limit(8).all(),
    }


def farmer(user):
    f = user.party
    if f is None:
        return {"profile_missing": True}
    lots = ProduceLot.query.filter_by(farmer_id=f.id)
    orders = SaleOrder.query.filter_by(farmer_id=f.id)
    paid = db.session.query(func.coalesce(func.sum(Settlement.net_amount), 0)).join(SaleOrder).filter(
        SaleOrder.farmer_id == f.id, Settlement.beneficiary_type == "FARMER", Settlement.status == "PAID").scalar()
    pending = db.session.query(func.coalesce(func.sum(SaleOrder.farmer_net), 0)).filter(
        SaleOrder.farmer_id == f.id, SaleOrder.status.in_(["PAYMENT_AUTHORIZED", "IN_TRANSIT", "DELIVERED", "DISPUTED"])).scalar()
    decisions = Auction.query.join(ProduceLot).filter(ProduceLot.farmer_id == f.id,
                                                      Auction.status == AuctionStatus.AWAITING_FARMER).all()
    live = Auction.query.join(ProduceLot).filter(ProduceLot.farmer_id == f.id, Auction.status == AuctionStatus.LIVE).all()
    return {
        "farmer": f,
        "kpi": {"lots": lots.count(), "active_lots": lots.filter(ProduceLot.status.notin_(["COMPLETED", "WITHDRAWN",
                                                                                          "REJECTED"])).count(),
                "sold": orders.filter(SaleOrder.status != "CANCELLED").count(), "received": float(paid or 0),
                "pending": float(pending or 0)},
        "decisions": decisions, "live": live,
        "recent_lots": lots.order_by(ProduceLot.id.desc()).limit(6).all(),
        "recent_orders": orders.order_by(SaleOrder.id.desc()).limit(5).all(),
    }


def buyer(user):
    b = user.party
    if b is None:
        return {"profile_missing": True}
    orders = SaleOrder.query.filter_by(buyer_id=b.id)
    live = Auction.query.filter(Auction.status == AuctionStatus.LIVE, Auction.apmc_id == b.apmc_id) \
        .order_by(Auction.end_at).limit(8).all()
    leading = [a for a in live if a.highest_bid and a.highest_bid.buyer_id == b.id]
    return {
        "buyer": b,
        "kpi": {"live": len(live), "leading": len(leading),
                "to_pay": orders.filter_by(status="PAYMENT_PENDING").count(),
                "in_transit": orders.filter_by(status="IN_TRANSIT").count(),
                "purchased_30d": float(orders.filter(SaleOrder.created_at >= utcnow() - timedelta(days=30),
                                                     SaleOrder.status != "CANCELLED")
                                       .with_entities(func.coalesce(func.sum(SaleOrder.gross_amount), 0)).scalar() or 0)},
        "live": live, "leading_ids": {a.id for a in leading},
        "to_pay": orders.filter_by(status="PAYMENT_PENDING").all(),
        "deliveries": Shipment.query.join(SaleOrder).filter(SaleOrder.buyer_id == b.id,
                                                            Shipment.status.in_(["DISPATCHED", "IN_TRANSIT"])).all(),
        "recent_orders": orders.order_by(SaleOrder.id.desc()).limit(6).all(),
    }


def transporter(user):
    t = user.party
    if t is None:
        return {"profile_missing": True}
    q = Shipment.query.filter_by(transporter_id=t.id)
    earned = db.session.query(func.coalesce(func.sum(Settlement.net_amount), 0)).filter(
        Settlement.beneficiary_type == "TRANSPORTER", Settlement.beneficiary_id == t.id, Settlement.status == "PAID").scalar()
    return {
        "transporter": t,
        "kpi": {"to_confirm": q.filter_by(status="ASSIGNED").count(), "active": q.filter(Shipment.status.in_(
            ["CONFIRMED", "PICKUP_VERIFIED", "DISPATCHED", "IN_TRANSIT"])).count(),
                "completed": t.trips_completed, "on_time": t.on_time_pct, "rating": t.rating, "earned": float(earned or 0),
                "drivers": t.drivers.count(), "vehicles": t.vehicles.count()},
        "active": q.filter(Shipment.status.in_(["ASSIGNED", "CONFIRMED", "PICKUP_VERIFIED", "DISPATCHED",
                                                "IN_TRANSIT"])).order_by(Shipment.id.desc()).all(),
        "expiring": [v for v in t.vehicles if v.document_issues(utcnow().date() + timedelta(days=30))] +
                    [d for d in t.drivers if not d.documents_valid(utcnow().date() + timedelta(days=30))],
    }


def driver(user):
    d = user.party
    if d is None:
        return {"profile_missing": True}
    return {"driver": d, "trips": Shipment.query.filter(Shipment.driver_id == d.id, Shipment.status.in_(
        ["CONFIRMED", "PICKUP_VERIFIED", "DISPATCHED", "IN_TRANSIT"])).all(),
            "history": Shipment.query.filter(Shipment.driver_id == d.id, Shipment.status.in_(
                ["DELIVERED", "CLOSED"])).order_by(Shipment.id.desc()).limit(10).all()}


def accounts(user):
    data = staff(user)
    data["payments_today"] = Payment.query.filter(Payment.paid_at >= utcnow() - timedelta(days=1)).count()
    data["escrow_held"] = float(db.session.query(func.coalesce(func.sum(Payment.amount), 0))
                                .filter(Payment.escrow_status == "HELD").scalar() or 0)
    data["paid_out_30d"] = float(db.session.query(func.coalesce(func.sum(Settlement.net_amount), 0))
                                 .filter(Settlement.status == "PAID", Settlement.paid_at >= utcnow() - timedelta(days=30))
                                 .scalar() or 0)
    data["pending_deliveries"] = Delivery.query.filter_by(status="DISCREPANCY").count()
    return data

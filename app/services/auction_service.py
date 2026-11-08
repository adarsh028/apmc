"""Module 10 - Auction & online bidding: scheduling, live bidding, proxy bids, anti-sniping,
winner selection, farmer acceptance, APMC approval, cancellation/reopening and direct offers."""
from datetime import timedelta
from decimal import Decimal

from app.extensions import db
from app.models.apmc import MarketSetting
from app.models.auction import Auction, AuctionStatus, Bid, ProxyBid
from app.models.seal import SealStatus
from app.services import audit_service, fraud_service, ledger_service, lifecycle, notification_service, settings_service
from app.services.errors import PermissionDenied, ValidationError
from app.utils.helpers import client_ip, money, utcnow
from app.utils.ids import next_id

A = AuctionStatus


def market_setting(apmc_id, commodity_id):
    return (MarketSetting.query.filter_by(apmc_id=apmc_id, commodity_id=commodity_id).first()
            or MarketSetting.query.filter_by(apmc_id=apmc_id, commodity_id=None).first())


def create(seal, actor, opening_price, reserve_price, start_at, end_at, min_increment=None, mode="AUCTION", terms=None):
    if not actor.can("auction.manage"):
        raise PermissionDenied("Not authorised to create auctions")
    if seal.status != SealStatus.ACTIVE:
        raise ValidationError(f"Seal must be ACTIVE to list (current {seal.status})")
    lot = seal.lot
    ms = market_setting(lot.apmc_id, lot.commodity_id)
    if ms and not ms.trading_open:
        raise ValidationError("Trading is currently closed for this commodity at the APMC")
    opening_price, reserve_price = money(opening_price), money(reserve_price)
    if opening_price <= 0 or reserve_price <= 0:
        raise ValidationError("Opening and reserve prices must be positive")
    if reserve_price < opening_price:
        raise ValidationError("Reserve price cannot be below the opening price")
    msp = lot.commodity.msp_per_unit
    if msp and reserve_price < msp:
        raise ValidationError(f"Reserve price cannot be below MSP Rs {msp}/{lot.unit}")
    if start_at is None or end_at is None or end_at <= start_at:
        raise ValidationError("End time must be after start time")
    if end_at <= utcnow():
        raise ValidationError("End time must be in the future")
    if (end_at - start_at) < timedelta(minutes=5):
        raise ValidationError("Auction must run at least 5 minutes")
    inc = money(min_increment or (ms.min_increment if ms else 10))
    if inc <= 0:
        raise ValidationError("Minimum increment must be positive")
    a = Auction(auction_no=next_id("auction", lot.apmc.code + "-" + utcnow().strftime("%y")), lot_id=lot.id,
                seal_id=seal.id, apmc_id=lot.apmc_id, mode=mode, quantity=lot.quantity, unit=lot.unit,
                opening_price=opening_price, reserve_price=reserve_price, min_increment=inc,
                start_at=start_at, end_at=end_at, original_end_at=end_at,
                anti_snipe_seconds=(ms.anti_snipe_seconds if ms else settings_service.get("auction.anti_snipe_seconds")),
                status=A.LIVE if start_at <= utcnow() else A.SCHEDULED, terms=terms, created_by_id=actor.id)
    db.session.add(a)
    db.session.flush()
    lifecycle.transition(seal, SealStatus.LISTED, actor, note=f"Listed in {a.auction_no}", meta={"auction": a.auction_no})
    audit_service.log("auction_created", "RECORD", a, new=a)
    from app.models.buyer import Buyer

    buyers = [b.user for b in Buyer.query.filter_by(apmc_id=lot.apmc_id, status="APPROVED") if b.user]
    notification_service.notify(buyers, "auction.scheduled", {
        "auction_no": a.auction_no, "commodity": lot.commodity.name, "qty": a.quantity, "unit": a.unit,
        "grade": lot.grade.code if lot.grade else "-", "start": f"{start_at:%d-%m-%Y %H:%M}"},
        link=f"/auctions/{a.id}")
    return a


def refresh_status(a):
    """Lazy state progression: SCHEDULED->LIVE at start, LIVE->CLOSED at end. Idempotent."""
    now = utcnow()
    changed = False
    if a.status == A.SCHEDULED and a.start_at <= now:
        a.status = A.LIVE
        changed = True
    if a.status == A.LIVE and a.end_at <= now:
        close(a)
        changed = True
    if a.status == A.AWAITING_FARMER and a.farmer_deadline and a.farmer_deadline <= now:
        farmer_decide(a, None, False, "No response within the acceptance window", system=True)
        changed = True
    return changed


def check_buyer_eligibility(a, buyer, amount=None):
    reasons = []
    if buyer.status != "APPROVED":
        reasons.append("Buyer is not approved by APMC")
    if not buyer.licence_valid():
        reasons.append("APMC trader licence is expired or not valid")
    from app.services import kyc_service

    if not kyc_service.has_verified(buyer, ["PAN", "GSTIN", "AADHAAR"]):
        reasons.append("KYC (PAN/GSTIN) not verified")
    if amount is not None:
        value = float(amount) * float(a.quantity)
        ms = market_setting(a.apmc_id, a.lot.commodity_id)
        min_dep = value * float(ms.min_deposit_pct if ms else 5) / 100
        if float(buyer.security_deposit or 0) < min_dep:
            reasons.append(f"Security deposit Rs {float(buyer.security_deposit or 0):,.2f} below required "
                           f"Rs {min_dep:,.2f} ({ms.min_deposit_pct if ms else 5}% of bid value)")
        exposure = value - _buyer_current_exposure(a, buyer)
        if exposure > buyer.available_limit:
            reasons.append(f"Bid value exceeds available credit/deposit limit (Rs {buyer.available_limit:,.2f})")
    return reasons


def _buyer_current_exposure(a, buyer):
    """Value already counted for this buyer in this auction (their current highest bid)."""
    b = a.bids.filter(Bid.buyer_id == buyer.id, Bid.status.in_(["VALID", "WINNING"])).order_by(Bid.amount.desc()).first()
    return float(b.amount) * float(a.quantity) if b else 0.0


def min_next_bid(a):
    hb = a.highest_bid
    return money(hb.amount + a.min_increment) if hb else money(a.opening_price)


def place_bid(a, buyer, amount, user=None, is_proxy=False, quantity=None, message=None):
    refresh_status(a)
    if a.status != A.LIVE:
        raise ValidationError(f"Auction is not live (status {a.status})")
    if a.lot.farmer.user_id and user is not None and a.lot.farmer.user_id == user.id:
        raise PermissionDenied("Sellers cannot bid on their own lot")
    amount = money(amount)
    reasons = check_buyer_eligibility(a, buyer, amount)
    if reasons:
        raise ValidationError("Not eligible to bid: " + "; ".join(reasons))
    prev = a.highest_bid
    prev_price = prev.amount if prev else None
    if a.mode == "AUCTION":
        need = min_next_bid(a)
        if amount < need:
            raise ValidationError(f"Bid must be at least Rs {need} (current Rs {a.current_price} + increment Rs {a.min_increment})")
        if prev and prev.buyer_id == buyer.id and not is_proxy:
            raise ValidationError("You already hold the highest bid")
    else:  # DIRECT offer
        if amount < a.opening_price:
            raise ValidationError(f"Offer must be at least the asking price Rs {a.opening_price}")
    now = utcnow()
    bid = Bid(auction_id=a.id, buyer_id=buyer.id, amount=amount, is_proxy=is_proxy, quantity=quantity or a.quantity,
              message=message, status="VALID", ip=client_ip(), created_at=now)
    db.session.add(bid)
    db.session.flush()
    if a.mode == "AUCTION" and prev and prev.id != bid.id:
        prev.status = "OUTBID"
        if prev.buyer.user and prev.buyer_id != buyer.id:
            notification_service.notify(prev.buyer.user, "auction.outbid", {
                "auction_no": a.auction_no, "price": amount, "unit": a.unit}, link=f"/auctions/{a.id}")
    # anti-sniping: extend if bid in last N seconds
    if a.anti_snipe_seconds and (a.end_at - now).total_seconds() <= a.anti_snipe_seconds:
        a.end_at = now + timedelta(seconds=a.anti_snipe_seconds)
        a.extensions_count = (a.extensions_count or 0) + 1
    audit_service.log("bid_placed", "RECORD", bid, remarks=f"{a.auction_no} Rs {amount}", apmc_id=a.apmc_id)
    fraud_service.on_bid(a, bid, prev_price)
    if a.mode == "AUCTION" and not is_proxy:
        _run_proxies(a)
    return bid


def _run_proxies(a, depth=0):
    """Resolve proxy (auto) bids: highest proxy max wins at second-highest + increment."""
    if depth > 50:
        return
    hb = a.highest_bid
    proxies = ProxyBid.query.filter_by(auction_id=a.id, active=True).all()
    contenders = [p for p in proxies if (not hb or p.buyer_id != hb.buyer_id) and
                  p.max_amount >= (hb.amount + a.min_increment if hb else a.opening_price)]
    if not contenders:
        return
    contenders.sort(key=lambda p: (-p.max_amount, p.created_at))
    top = contenders[0]
    holder_proxy = next((p for p in proxies if hb and p.buyer_id == hb.buyer_id), None)
    ceiling = max([float(c.max_amount) for c in contenders[1:]] +
                  ([float(holder_proxy.max_amount)] if holder_proxy else []) + [float(hb.amount) if hb else 0])
    target = Decimal(str(ceiling)) + a.min_increment if (hb or len(contenders) > 1) else a.opening_price
    target = money(min(target, top.max_amount))
    if hb and target < hb.amount + a.min_increment:
        return
    try:
        place_bid(a, top.buyer, target, is_proxy=True)
    except ValidationError:
        top.active = False
        return
    if holder_proxy and holder_proxy.max_amount >= a.highest_bid.amount + a.min_increment:
        _run_proxies(a, depth + 1)


def set_proxy(a, buyer, max_amount, user=None):
    refresh_status(a)
    if a.mode != "AUCTION":
        raise ValidationError("Auto-bid is only available in auctions")
    if a.status not in (A.LIVE, A.SCHEDULED):
        raise ValidationError("Auction is not open")
    max_amount = money(max_amount)
    reasons = check_buyer_eligibility(a, buyer, max_amount)
    if reasons:
        raise ValidationError("Not eligible: " + "; ".join(reasons))
    if max_amount < min_next_bid(a):
        raise ValidationError(f"Maximum must be at least Rs {min_next_bid(a)}")
    p = ProxyBid.query.filter_by(auction_id=a.id, buyer_id=buyer.id).first()
    if p is None:
        p = ProxyBid(auction_id=a.id, buyer_id=buyer.id, max_amount=max_amount, created_at=utcnow())
        db.session.add(p)
    else:
        p.max_amount, p.active = max_amount, True
    db.session.flush()
    audit_service.log("proxy_bid_set", "RECORD", p, remarks=f"{a.auction_no} max Rs {max_amount}", apmc_id=a.apmc_id)
    if a.status == A.LIVE:
        _run_proxies(a)
    return p


def close(a, actor=None):
    """End bidding, pick the winner (highest valid >= reserve), move to farmer acceptance."""
    if a.status != A.LIVE:
        raise ValidationError("Only live auctions can be closed")
    a.closed_at = utcnow()
    for p in ProxyBid.query.filter_by(auction_id=a.id, active=True):
        p.active = False
    valid = a.bids.filter(Bid.status.in_(["VALID", "WINNING"])).order_by(Bid.amount.desc(), Bid.id.asc()).all()
    winner = valid[0] if valid else None
    if winner is None or winner.amount < a.reserve_price:
        a.status = A.NO_SALE
        reason = "No bids received" if winner is None else "Highest bid below reserve price"
        for b in valid:
            b.status = "LOST"
        lifecycle.transition(a.seal, SealStatus.ACTIVE, actor, note=f"{a.auction_no}: {reason}", system=True)
        _anchor_result(a)
        audit_service.log("auction_closed_no_sale", "RECORD", a, remarks=reason)
        if a.lot.farmer.user:
            notification_service.notify(a.lot.farmer.user, "auction.no_sale", {"auction_no": a.auction_no,
                                                                                "reason": reason})
        return a
    winner.status = "WINNING"
    for b in valid[1:]:
        b.status = "LOST"
    a.winning_bid_id = winner.id
    a.status = A.AWAITING_FARMER
    hours = settings_service.get("auction.farmer_accept_hours")
    ms = market_setting(a.apmc_id, a.lot.commodity_id)
    if ms and ms.farmer_accept_hours:
        hours = ms.farmer_accept_hours
    a.farmer_deadline = utcnow() + timedelta(hours=int(hours))
    db.session.flush()
    lifecycle.transition(a.seal, SealStatus.AUCTIONED, actor, note=f"{a.auction_no} closed at Rs {winner.amount}",
                         context={"auction": a}, system=True)
    fraud_service.on_auction_closed(a)
    audit_service.log("auction_closed", "RECORD", a, remarks=f"winner bid {winner.id} Rs {winner.amount}")
    if a.lot.farmer.user:
        notification_service.notify(a.lot.farmer.user, "auction.closed_farmer", {
            "auction_no": a.auction_no, "lot_no": a.lot.lot_no, "price": winner.amount, "unit": a.unit,
            "deadline": f"{a.farmer_deadline:%d-%m-%Y %H:%M}"}, link=f"/auctions/{a.id}",
            channels=["IN_APP", "SMS"])
    if winner.buyer.user:
        notification_service.notify(winner.buyer.user, "auction.won", {
            "auction_no": a.auction_no, "price": winner.amount, "unit": a.unit}, link=f"/auctions/{a.id}")
    return a


def select_offer(a, bid, farmer_user):
    """DIRECT mode: farmer picks one offer (acts as winner) after offer window or any time while live."""
    if a.mode != "DIRECT":
        raise ValidationError("Not a direct-offer listing")
    if a.status not in (A.LIVE, A.CLOSED):
        raise ValidationError("Offers are not open")
    if a.lot.farmer.user_id != farmer_user.id:
        raise PermissionDenied("Only the selling farmer can select an offer")
    if bid.auction_id != a.id or bid.status not in ("VALID",):
        raise ValidationError("Invalid offer")
    if bid.amount < a.reserve_price:
        raise ValidationError("Offer is below your reserve price")
    a.status = A.LIVE
    a.closed_at = utcnow()
    for b in a.bids.filter(Bid.status == "VALID"):
        b.status = "LOST" if b.id != bid.id else "WINNING"
    a.winning_bid_id = bid.id
    a.status = A.AWAITING_FARMER
    db.session.flush()
    lifecycle.transition(a.seal, SealStatus.AUCTIONED, farmer_user, note=f"Offer {bid.id} selected",
                         context={"auction": a}, system=True)
    return farmer_decide(a, farmer_user, True, None)


def farmer_decide(a, farmer_user, accept, reason=None, system=False):
    if a.status != A.AWAITING_FARMER:
        raise ValidationError("Auction is not awaiting farmer decision")
    if not system and (farmer_user is None or a.lot.farmer.user_id != farmer_user.id):
        raise PermissionDenied("Only the selling farmer can accept or reject")
    a.farmer_decided_at = utcnow()
    if accept:
        a.farmer_decision = "ACCEPTED"
        if settings_service.get("workflow.require_apmc_auction_approval"):
            a.status = A.AWAITING_APMC
            from app.utils.permissions import Role

            notification_service.notify_role(Role.APMC_OFFICER, "auction.approval_needed", {
                "auction_no": a.auction_no, "price": a.winning_bid.amount, "unit": a.unit},
                link=f"/auctions/{a.id}", apmc_id=a.apmc_id)
            audit_service.log("auction_farmer_accepted", "APPROVAL", a, user=farmer_user)
        else:
            a.apmc_decision = "APPROVED"
            audit_service.log("auction_farmer_accepted", "APPROVAL", a, user=farmer_user)
            _confirm(a, farmer_user)
    else:
        a.farmer_decision = "REJECTED"
        a.farmer_reject_reason = reason
        a.status = A.NO_SALE
        if a.winning_bid:
            a.winning_bid.status = "LOST"
        lifecycle.transition(a.seal, SealStatus.ACTIVE, farmer_user, note=f"Farmer rejected: {reason}", system=True)
        _anchor_result(a)
        audit_service.log("auction_farmer_rejected", "APPROVAL", a, remarks=reason, user=farmer_user)
        if a.winning_bid and a.winning_bid.buyer.user:
            notification_service.notify(a.winning_bid.buyer.user, "auction.no_sale", {
                "auction_no": a.auction_no, "reason": f"Farmer declined the bid. {reason or ''}"})
    return a


def apmc_decide(a, officer, approve, remarks=None):
    if not officer.can("auction.approve"):
        raise PermissionDenied("Not authorised to approve auction results")
    if a.status != A.AWAITING_APMC:
        raise ValidationError("Auction is not awaiting APMC approval")
    a.apmc_decided_by_id = officer.id
    a.apmc_decided_at = utcnow()
    a.apmc_remarks = remarks
    if approve:
        a.apmc_decision = "APPROVED"
        audit_service.log("auction_apmc_approved", "APPROVAL", a, remarks=remarks)
        return _confirm(a, officer)
    if not remarks:
        raise ValidationError("Reason is required to reject an auction result")
    a.apmc_decision = "REJECTED"
    a.status = A.REJECTED
    if a.winning_bid:
        a.winning_bid.status = "REJECTED"
        a.winning_bid.reject_reason = remarks
    lifecycle.transition(a.seal, SealStatus.ACTIVE, officer, note=f"APMC rejected result: {remarks}", system=True)
    _anchor_result(a)
    audit_service.log("auction_apmc_rejected", "APPROVAL", a, remarks=remarks)
    return a


def _confirm(a, actor):
    from app.services import sale_service

    a.status = A.CONFIRMED
    a.winning_bid.status = "WON"
    order = sale_service.create_from_auction(a, actor)
    lifecycle.transition(a.seal, SealStatus.SOLD, actor, note=f"Sale order {order.order_no}",
                         context={"auction": a, "order": order}, system=True)
    _anchor_result(a)
    return a


def _anchor_result(a):
    payload = {"auction_no": a.auction_no, "seal": a.seal.seal_id, "status": a.status,
               "winning_bid": a.winning_bid_id, "amount": str(a.winning_bid.amount) if a.winning_bid else None,
               "bids": [(b.id, str(b.amount), b.created_at.isoformat()) for b in a.bids.order_by(Bid.id)]}
    from app.utils.crypto import hash_obj

    a.result_hash = hash_obj(payload)
    ledger_service.anchor("AUCTION_RESULT", "auction", a.auction_no, payload)


def cancel(a, officer, reason):
    if not officer.can("auction.manage"):
        raise PermissionDenied("Not authorised")
    if a.status not in (A.SCHEDULED, A.LIVE, A.AWAITING_FARMER, A.AWAITING_APMC):
        raise ValidationError(f"Auction in status {a.status} cannot be cancelled")
    if not reason:
        raise ValidationError("Cancellation reason is required")
    a.status = A.CANCELLED
    a.cancel_reason = reason
    for b in a.bids.filter(Bid.status.in_(["VALID", "WINNING"])):
        b.status = "REJECTED"
        b.reject_reason = "Auction cancelled"
    for p in ProxyBid.query.filter_by(auction_id=a.id, active=True):
        p.active = False
    if a.seal.status in (SealStatus.LISTED, SealStatus.AUCTIONED):
        lifecycle.transition(a.seal, SealStatus.ACTIVE, officer, note=f"Auction cancelled: {reason}", system=True)
    audit_service.log("auction_cancelled", "APPROVAL", a, remarks=reason)
    return a


def reopen(a, officer, start_at, end_at, opening_price=None, reserve_price=None):
    if a.status not in (A.NO_SALE, A.CANCELLED, A.REJECTED):
        raise ValidationError("Only closed-without-sale, cancelled or rejected auctions can be reopened")
    new = create(a.seal, officer, opening_price or a.opening_price, reserve_price or a.reserve_price, start_at, end_at,
                 a.min_increment, a.mode, a.terms)
    new.reopened_from_id = a.id
    audit_service.log("auction_reopened", "APPROVAL", new, remarks=f"from {a.auction_no}")
    return new


def tick_all():
    """Scheduled job: advance all time-based auction states."""
    n = 0
    for a in Auction.query.filter(Auction.status.in_([A.SCHEDULED, A.LIVE, A.AWAITING_FARMER])).all():
        if refresh_status(a):
            n += 1
    return n


def snapshot(a, viewer_buyer=None):
    """JSON state used by the live (SSE/polling) auction screen. Reserve price is never exposed."""
    hb = a.highest_bid
    bids = a.bids.limit(15).all()
    return {
        "id": a.id, "auction_no": a.auction_no, "status": a.status, "mode": a.mode,
        "current_price": float(a.current_price), "min_next_bid": float(min_next_bid(a)),
        "opening_price": float(a.opening_price), "min_increment": float(a.min_increment),
        "end_at": a.end_at.isoformat() + "Z", "start_at": a.start_at.isoformat() + "Z",
        "server_now": utcnow().isoformat() + "Z", "extensions": a.extensions_count,
        "bid_count": a.bids.count(), "bidder_count": a.bidder_count,
        "reserve_met": bool(hb and hb.amount >= a.reserve_price),
        "leading": bool(viewer_buyer and hb and hb.buyer_id == viewer_buyer.id),
        "bids": [{"id": b.id, "bidder": ("You" if viewer_buyer and b.buyer_id == viewer_buyer.id
                                         else f"Bidder #{b.buyer_id * 7919 % 1000:03d}"),
                  "amount": float(b.amount), "time": b.created_at.isoformat() + "Z", "status": b.status,
                  "proxy": b.is_proxy} for b in bids],
    }

"""Module 10 (UI) - auctions & online bidding (live via SSE with polling fallback), direct offers,
farmer acceptance, APMC approval, cancel / reopen."""
import json
import time
from datetime import timedelta

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    jsonify,
    render_template,
    request,
    stream_with_context,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import or_

from app.extensions import db
from app.models import Apmc, Commodity, Grade, ProduceLot
from app.models.auction import Auction, AuctionStatus, Bid, ProxyBid
from app.models.seal import Seal
from app.services import auction_service
from app.services.errors import ValidationError
from app.utils.geo import haversine_km
from app.utils.helpers import utcnow
from app.utils.permissions import Role, permission_required
from app.utils.web import form_data, get_or_404, json_run, run

bp = Blueprint("auctions", __name__, url_prefix="/auctions")
A = AuctionStatus


def _can_view(a):
    u = current_user
    if u.role in Role.STAFF:
        return u.role in (Role.ADMIN, Role.AUDITOR) or not u.apmc_id or a.apmc_id == u.apmc_id
    if u.role == Role.FARMER:
        return u.party is not None and a.lot.farmer_id == u.party.id
    if u.role == Role.BUYER:
        return True
    return False


def _auction_or_404(auction_id):
    a = get_or_404(Auction, auction_id)
    if not _can_view(a):
        abort(403)
    return a


def _buyer():
    return current_user.party if current_user.role == Role.BUYER else None


@bp.get("/")
@login_required
def index():
    tab = request.args.get("tab", "live")
    q = Auction.query.join(ProduceLot, ProduceLot.id == Auction.lot_id)
    u = current_user
    if u.role == Role.FARMER:
        q = q.filter(ProduceLot.farmer_id == (u.party.id if u.party else -1))
    elif u.role in Role.STAFF and u.role not in (Role.ADMIN, Role.AUDITOR) and u.apmc_id:
        q = q.filter(Auction.apmc_id == u.apmc_id)
    elif u.role not in Role.STAFF and u.role != Role.BUYER:
        abort(403)
    # advance time-based states for visible open auctions
    for a in q.filter(Auction.status.in_([A.SCHEDULED, A.LIVE, A.AWAITING_FARMER])).all():
        auction_service.refresh_status(a)
    db.session.commit()
    buyer = _buyer()
    if tab == "live":
        q = q.filter(Auction.status == A.LIVE)
    elif tab == "upcoming":
        q = q.filter(Auction.status == A.SCHEDULED)
    elif tab == "pending":
        q = q.filter(Auction.status.in_([A.AWAITING_FARMER, A.AWAITING_APMC, A.CLOSED]))
    elif tab == "closed":
        q = q.filter(Auction.status.in_([A.CONFIRMED, A.NO_SALE, A.CANCELLED, A.REJECTED]))
    elif tab == "mine" and buyer:
        q = q.filter(Auction.id.in_(db.session.query(Bid.auction_id).filter(Bid.buyer_id == buyer.id)))
    if request.args.get("commodity"):
        q = q.filter(ProduceLot.commodity_id == int(request.args["commodity"]))
    if request.args.get("grade"):
        q = q.join(Grade, Grade.id == ProduceLot.grade_id).filter(Grade.code == request.args["grade"])
    if request.args.get("apmc"):
        q = q.filter(Auction.apmc_id == int(request.args["apmc"]))
    if request.args.get("mode"):
        q = q.filter(Auction.mode == request.args["mode"])
    if request.args.get("q"):
        like = f"%{request.args['q']}%"
        q = q.filter(or_(Auction.auction_no.ilike(like), ProduceLot.lot_no.ilike(like)))
    rows = q.order_by(Auction.end_at.asc() if tab in ("live", "upcoming") else Auction.id.desc()).limit(200).all()
    pmin, pmax = request.args.get("min_price", type=float), request.args.get("max_price", type=float)
    maxkm = request.args.get("max_km", type=float)
    items = []
    for a in rows:
        price = float(a.current_price)
        if (pmin is not None and price < pmin) or (pmax is not None and price > pmax):
            continue
        dist = None
        if buyer and buyer.lat is not None and a.lot.source_lat is not None:
            dist = round(haversine_km(buyer.lat, buyer.lng, a.lot.source_lat, a.lot.source_lng), 1)
            if maxkm is not None and dist > maxkm:
                continue
        hb = a.highest_bid
        items.append({"a": a, "price": price, "dist": dist, "leading": bool(buyer and hb and hb.buyer_id == buyer.id)})
    if request.args.get("sort") == "distance":
        items.sort(key=lambda x: (x["dist"] is None, x["dist"] or 0))
    elif request.args.get("sort") == "price":
        items.sort(key=lambda x: x["price"])
    grades = sorted({g.code for g in Grade.query.all()})
    return render_template("auctions/index.html", items=items, tab=tab, buyer=buyer,
                           commodities=Commodity.query.filter_by(active=True).order_by(Commodity.name).all(),
                           grades=grades, apmcs=Apmc.query.filter_by(active=True).all())


@bp.route("/new/<seal_id>", methods=["GET", "POST"])
@login_required
@permission_required("auction.manage")
def new(seal_id):
    seal = Seal.query.filter_by(seal_id=seal_id).first_or_404()
    ms = auction_service.market_setting(seal.apmc_id, seal.lot.commodity_id)
    if request.method == "POST":
        data = form_data(datetimes=("start_at", "end_at"))
        return run(lambda: auction_service.create(seal, current_user, data.get("opening_price"), data.get("reserve_price"),
                                                  data.get("start_at"), data.get("end_at"), data.get("min_increment"),
                                                  data.get("mode") or "AUCTION", data.get("terms")),
                   lambda a: f"Auction {a.auction_no} created and lot listed.",
                   lambda a: url_for("auctions.detail", auction_id=a.id))[1]
    now = utcnow().replace(second=0, microsecond=0)
    dur = ms.auction_duration_minutes if ms else 60
    lot = seal.lot
    suggested = float(lot.expected_price or lot.commodity.msp_per_unit or 0)
    from app.models.sale import SaleOrder

    recent = (SaleOrder.query.filter(SaleOrder.commodity_id == lot.commodity_id, SaleOrder.status != "CANCELLED")
              .order_by(SaleOrder.id.desc()).limit(10).all())
    if recent:
        suggested = round(sum(float(o.unit_price) for o in recent) / len(recent), 2)
    defaults = {"start_at": now.strftime("%Y-%m-%dT%H:%M"),
                "end_at": (now + timedelta(minutes=dur)).strftime("%Y-%m-%dT%H:%M"),
                "min_increment": ms.min_increment if ms else 10, "opening_price": suggested or None,
                "reserve_price": suggested or None}
    return render_template("auctions/new.html", seal=seal, ms=ms, d=defaults, recent=recent)


@bp.get("/<int:auction_id>")
@login_required
def detail(auction_id):
    a = _auction_or_404(auction_id)
    if auction_service.refresh_status(a):
        db.session.commit()
    buyer = _buyer()
    eligibility = auction_service.check_buyer_eligibility(a, buyer) if buyer else []
    proxy = ProxyBid.query.filter_by(auction_id=a.id, buyer_id=buyer.id).first() if buyer else None
    staff = current_user.role in Role.STAFF
    is_farmer = current_user.role == Role.FARMER and current_user.party and a.lot.farmer_id == current_user.party.id
    bids = a.bids.order_by(Bid.id.desc()).limit(100).all()
    offers = a.bids.filter(Bid.status == "VALID").order_by(Bid.amount.desc()).all() if a.mode == "DIRECT" else []
    snap = auction_service.snapshot(a, buyer)
    return render_template("auctions/detail.html", a=a, lot=a.lot, seal=a.seal, insp=a.seal.inspection, buyer=buyer,
                           eligibility=eligibility, proxy=proxy, staff=staff, is_farmer=is_farmer, bids=bids,
                           offers=offers, snap=snap, now=utcnow(), A=A)


def _bid_view(auction_id, fn, success):
    a = _auction_or_404(auction_id)
    buyer = _buyer()
    if buyer is None:
        abort(403)
    if request.is_json or request.accept_mimetypes.best == "application/json":
        return json_run(lambda: (fn(a, buyer), auction_service.snapshot(a, buyer))[1])
    return run(lambda: fn(a, buyer), success, url_for("auctions.detail", auction_id=a.id))[1]


@bp.post("/<int:auction_id>/bid")
@login_required
@permission_required("auction.bid")
def bid(auction_id):
    payload = request.get_json(silent=True) or request.form
    amount = payload.get("amount")
    qty = payload.get("quantity") or None
    msg = payload.get("message")

    def go(a, buyer):
        if not amount:
            raise ValidationError("Enter a bid amount")
        return auction_service.place_bid(a, buyer, amount, current_user, quantity=qty, message=msg)

    return _bid_view(auction_id, go, "Bid placed.")


@bp.post("/<int:auction_id>/proxy")
@login_required
@permission_required("auction.bid")
def proxy(auction_id):
    payload = request.get_json(silent=True) or request.form

    def go(a, buyer):
        if payload.get("disable"):
            p = ProxyBid.query.filter_by(auction_id=a.id, buyer_id=buyer.id).first()
            if p:
                p.active = False
            return p
        return auction_service.set_proxy(a, buyer, payload.get("max_amount"), current_user)

    return _bid_view(auction_id, go, "Auto-bid updated.")


@bp.get("/<int:auction_id>/state")
@login_required
def state(auction_id):
    a = _auction_or_404(auction_id)
    if auction_service.refresh_status(a):
        db.session.commit()
    return jsonify(auction_service.snapshot(a, _buyer()))


@bp.get("/<int:auction_id>/stream")
@login_required
def stream(auction_id):
    """Server-Sent Events: pushes the auction snapshot when it changes (heartbeat every ~2 s, ~60 s per
    connection - the browser's EventSource reconnects automatically)."""
    a = _auction_or_404(auction_id)
    buyer_id = _buyer().id if _buyer() else None
    app = current_app._get_current_object()
    max_seconds = max(1, min(int(request.args.get("t", 60)), 120))
    db.session.commit()  # release any read transaction before streaming (SQLite locking)

    def gen():
        last = None
        start = time.time()
        yield "retry: 3000\n\n"
        while time.time() - start < max_seconds:
            with app.app_context():
                try:
                    a2 = db.session.get(Auction, auction_id)
                    if auction_service.refresh_status(a2):
                        db.session.commit()
                    from app.models.buyer import Buyer

                    b = db.session.get(Buyer, buyer_id) if buyer_id else None
                    snap = auction_service.snapshot(a2, b)
                finally:
                    db.session.remove()
            body = json.dumps(snap)
            if body != last:
                yield f"event: snapshot\ndata: {body}\n\n"
                last = body
            else:
                yield ": hb\n\n"
            if snap["status"] not in (A.LIVE, A.SCHEDULED):
                break
            time.sleep(2)

    _ = a
    return Response(stream_with_context(gen()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@bp.post("/<int:auction_id>/close")
@login_required
@permission_required("auction.manage")
def close(auction_id):
    a = _auction_or_404(auction_id)

    def go():
        if a.end_at > utcnow():
            a.end_at = utcnow()
        return auction_service.close(a, current_user)

    return run(go, "Auction closed.", url_for("auctions.detail", auction_id=a.id))[1]


@bp.post("/<int:auction_id>/farmer")
@login_required
def farmer_decide(auction_id):
    a = _auction_or_404(auction_id)
    accept = request.form.get("decision") == "accept"
    return run(lambda: auction_service.farmer_decide(a, current_user, accept, request.form.get("reason")),
               "Winning bid accepted." if accept else "Winning bid rejected; the lot returns to active.",
               url_for("auctions.detail", auction_id=a.id))[1]


@bp.post("/<int:auction_id>/select/<int:bid_id>")
@login_required
def select_offer(auction_id, bid_id):
    a = _auction_or_404(auction_id)
    b = get_or_404(Bid, bid_id)
    return run(lambda: auction_service.select_offer(a, b, current_user), "Offer accepted.",
               url_for("auctions.detail", auction_id=a.id))[1]


@bp.post("/<int:auction_id>/apmc")
@login_required
@permission_required("auction.approve")
def apmc_decide(auction_id):
    a = _auction_or_404(auction_id)
    approve = request.form.get("decision") == "approve"
    res, resp, err = run(lambda: auction_service.apmc_decide(a, current_user, approve, request.form.get("remarks")),
                         "Result approved - sale order created." if approve else "Auction result rejected.",
                         url_for("auctions.detail", auction_id=a.id))
    if err is None and approve and a.sale_order:
        from flask import redirect

        return redirect(url_for("orders.detail", order_id=a.sale_order.id))
    return resp


@bp.post("/<int:auction_id>/cancel")
@login_required
@permission_required("auction.manage")
def cancel(auction_id):
    a = _auction_or_404(auction_id)
    return run(lambda: auction_service.cancel(a, current_user, request.form.get("reason")), "Auction cancelled.",
               url_for("auctions.detail", auction_id=a.id))[1]


@bp.post("/<int:auction_id>/reopen")
@login_required
@permission_required("auction.manage")
def reopen(auction_id):
    a = _auction_or_404(auction_id)
    data = form_data(datetimes=("start_at", "end_at"))
    return run(lambda: auction_service.reopen(a, current_user, data.get("start_at"), data.get("end_at"),
                                              data.get("opening_price"), data.get("reserve_price")),
               lambda n: f"Re-opened as {n.auction_no}.", lambda n: url_for("auctions.detail", auction_id=n.id))[1]

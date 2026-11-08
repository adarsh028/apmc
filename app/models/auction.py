"""Module 10 - Auction and Online Bidding."""
from app.extensions import db
from app.models.base import Money, SerializeMixin, TimestampMixin


class AuctionStatus:
    SCHEDULED = "SCHEDULED"
    LIVE = "LIVE"
    CLOSED = "CLOSED"  # bidding ended, winner computed
    AWAITING_FARMER = "AWAITING_FARMER"
    AWAITING_APMC = "AWAITING_APMC"
    CONFIRMED = "CONFIRMED"  # sale order created
    NO_SALE = "NO_SALE"  # no valid bid / below reserve / farmer rejected
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"  # APMC rejected the result
    OPEN_STATES = [SCHEDULED, LIVE]
    ALL = [SCHEDULED, LIVE, CLOSED, AWAITING_FARMER, AWAITING_APMC, CONFIRMED, NO_SALE, CANCELLED, REJECTED]


class Auction(TimestampMixin, SerializeMixin, db.Model):
    __tablename__ = "auctions"
    id = db.Column(db.Integer, primary_key=True)
    auction_no = db.Column(db.String(40), unique=True, nullable=False, index=True)
    lot_id = db.Column(db.Integer, db.ForeignKey("produce_lots.id"), nullable=False, index=True)
    seal_id = db.Column(db.Integer, db.ForeignKey("seals.id"), nullable=False, index=True)
    apmc_id = db.Column(db.Integer, db.ForeignKey("apmcs.id"), nullable=False, index=True)
    mode = db.Column(db.String(8), default="AUCTION")  # AUCTION | DIRECT (direct offers/tender)
    quantity = db.Column(db.Numeric(12, 3), nullable=False)
    unit = db.Column(db.String(8), default="QTL")
    opening_price = db.Column(Money, nullable=False)  # per unit
    reserve_price = db.Column(Money, nullable=False)  # per unit, hidden from buyers
    min_increment = db.Column(Money, nullable=False)
    start_at = db.Column(db.DateTime, nullable=False, index=True)
    end_at = db.Column(db.DateTime, nullable=False, index=True)
    original_end_at = db.Column(db.DateTime, nullable=False)
    anti_snipe_seconds = db.Column(db.Integer, default=60)
    extensions_count = db.Column(db.Integer, default=0)
    terms = db.Column(db.Text)
    status = db.Column(db.String(16), default=AuctionStatus.SCHEDULED, nullable=False, index=True)
    winning_bid_id = db.Column(db.Integer, db.ForeignKey("bids.id", use_alter=True))
    closed_at = db.Column(db.DateTime)
    farmer_deadline = db.Column(db.DateTime)
    farmer_decision = db.Column(db.String(10))  # ACCEPTED | REJECTED
    farmer_decided_at = db.Column(db.DateTime)
    farmer_reject_reason = db.Column(db.String(255))
    apmc_decision = db.Column(db.String(10))
    apmc_decided_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    apmc_decided_at = db.Column(db.DateTime)
    apmc_remarks = db.Column(db.String(255))
    cancel_reason = db.Column(db.String(255))
    reopened_from_id = db.Column(db.Integer, db.ForeignKey("auctions.id"))
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    result_hash = db.Column(db.String(64))

    lot = db.relationship("ProduceLot", backref=db.backref("auctions", lazy="dynamic"))
    seal = db.relationship("Seal")
    apmc = db.relationship("Apmc")
    bids = db.relationship("Bid", backref="auction", lazy="dynamic", foreign_keys="Bid.auction_id",
                           order_by="Bid.id.desc()")
    winning_bid = db.relationship("Bid", foreign_keys=[winning_bid_id], post_update=True)
    created_by = db.relationship("User", foreign_keys=[created_by_id])
    apmc_decided_by = db.relationship("User", foreign_keys=[apmc_decided_by_id])

    @property
    def highest_bid(self):
        return self.bids.filter(Bid.status.in_(["VALID", "WINNING", "WON"])).order_by(
            Bid.amount.desc(), Bid.id.asc()).first()

    @property
    def current_price(self):
        hb = self.highest_bid
        return hb.amount if hb else self.opening_price

    @property
    def bidder_count(self):
        return db.session.query(db.func.count(db.distinct(Bid.buyer_id))).filter(Bid.auction_id == self.id).scalar()


class Bid(db.Model):
    __tablename__ = "bids"
    id = db.Column(db.Integer, primary_key=True)
    auction_id = db.Column(db.Integer, db.ForeignKey("auctions.id"), nullable=False, index=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey("buyers.id"), nullable=False, index=True)
    amount = db.Column(Money, nullable=False)  # per unit
    quantity = db.Column(db.Numeric(12, 3))  # for DIRECT offers (partial not allowed in auctions)
    is_proxy = db.Column(db.Boolean, default=False)
    message = db.Column(db.String(255))
    status = db.Column(db.String(10), default="VALID", index=True)  # VALID OUTBID WINNING WON LOST REJECTED WITHDRAWN
    reject_reason = db.Column(db.String(255))
    ip = db.Column(db.String(45))
    created_at = db.Column(db.DateTime, nullable=False, index=True)

    buyer = db.relationship("Buyer")


class ProxyBid(db.Model):
    """Automatic bidding: system bids on the buyer's behalf up to max_amount."""

    __tablename__ = "proxy_bids"
    id = db.Column(db.Integer, primary_key=True)
    auction_id = db.Column(db.Integer, db.ForeignKey("auctions.id"), nullable=False, index=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey("buyers.id"), nullable=False)
    max_amount = db.Column(Money, nullable=False)
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, nullable=False)
    __table_args__ = (db.UniqueConstraint("auction_id", "buyer_id", name="uq_proxy_bid"),)

    buyer = db.relationship("Buyer")

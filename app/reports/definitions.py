"""Report definitions — one per report code in the specification ("Standardized Report Format Designs").

Each builder receives a ReportContext and returns a dict:
    {"rows": [[...], ...], "columns": optional override, "sections": [section, ...]}
where a section is one of
    {"title": str, "kind": "kv", "rows": [[label, value], ...]}
    {"title": str, "kind": "table", "columns": [...], "rows": [[...]]}
    {"title": str, "kind": "text", "text": str}
Rows hold plain JSON-serialisable values (strings / numbers); the "Sr. No." column is added by
the service, so builders return rows without it.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import zip_longest
from statistics import fmean

from sqlalchemy import func

from app.extensions import db
from app.models import (
    Auction,
    AuditLog,
    BankAccount,
    Bid,
    Buyer,
    Commodity,
    ComplianceCheck,
    Delivery,
    Document,
    Farmer,
    FraudAlert,
    Grievance,
    Inspection,
    KycVerification,
    LabTest,
    LedgerEntry,
    Payment,
    ProduceLot,
    Refund,
    SaleOrder,
    Seal,
    SealEvent,
    SealScan,
    Settlement,
    Shipment,
    ShipmentEvent,
    TrackingPoint,
    Transporter,
    User,
)

# ------------------------------------------------------------------ helpers


def v(x):
    """Normalise a value for the frozen snapshot."""
    if x is None:
        return ""
    if isinstance(x, Decimal):
        return float(x)
    if isinstance(x, datetime):
        return x.strftime("%Y-%m-%d %H:%M")
    if isinstance(x, date):
        return x.isoformat()
    if isinstance(x, bool):
        return "Yes" if x else "No"
    return x


def money(x):
    return round(float(x or 0), 2)


@dataclass
class ReportContext:
    apmc: object
    date_from: date
    date_to: date
    params: dict = field(default_factory=dict)

    @property
    def start(self):
        return datetime.combine(self.date_from, time.min)

    @property
    def end(self):
        return datetime.combine(self.date_to + timedelta(days=1), time.min)

    def period(self, col, q):
        return q.filter(col >= self.start, col < self.end)

    def scope(self, col, q):
        return q.filter(col == self.apmc.id) if self.apmc is not None else q


def _user_name(uid):
    if not uid:
        return ""
    u = db.session.get(User, uid)
    return f"{u.full_name} ({u.designation or u.role_label})" if u else ""


def _kyc(subject_type, subject_id, types=None):
    q = KycVerification.query.filter_by(subject_type=subject_type, subject_id=subject_id, is_current=True)
    if types:
        q = q.filter(KycVerification.id_type.in_(types))
    rows = q.order_by(KycVerification.id.desc()).all()
    ver = [k for k in rows if k.status == "VERIFIED"]
    return (ver or rows or [None])[0]


def _bank_status(owner_type, owner_id):
    b = BankAccount.query.filter_by(owner_type=owner_type, owner_id=owner_id).order_by(BankAccount.id.desc()).first()
    if b is None:
        return "NOT PROVIDED"
    return "VERIFIED" if b.verified else "PENDING"


def _doc_status(owner_type, owner_id):
    docs = Document.query.filter_by(owner_type=owner_type, owner_id=owner_id, is_latest=True, archived=False).all()
    if not docs:
        return "NO DOCUMENTS"
    st = Counter(d.verification_status for d in docs)
    if st.get("REJECTED"):
        return "REJECTED"
    if st.get("PENDING"):
        return f"PENDING ({st['PENDING']}/{len(docs)})"
    return "VERIFIED"


def _validity(d):
    if not d:
        return "MISSING"
    return f"{d.isoformat()} ({'VALID' if d >= date.today() else 'EXPIRED'})"


# ------------------------------------------------------------------ 2. FRR


def build_frr(ctx):
    q = ctx.period(Farmer.created_at, ctx.scope(Farmer.apmc_id, Farmer.query)).order_by(Farmer.id)
    rows, statuses = [], Counter()
    for f in q:
        statuses[f.status] += 1
        k = _kyc("farmer", f.id)
        rows.append([f.farmer_code, f.full_name, k.id_type if k else "", k.masked_value if k else "", f.mobile,
                     ", ".join(x for x in (f.village, f.taluka, f.district) if x), f"{f.total_land_ha:.3f} ha",
                     _bank_status("farmer", f.id), _doc_status("farmer", f.id), f.apmc_reg_no, v(f.created_at),
                     f.status, _user_name(f.approved_by_id), f.status_reason or ""])
    total = sum(statuses.values())
    return {"rows": rows, "sections": [{"title": "Summary", "kind": "kv", "rows": [
        ["Total applications received", total], ["Total farmers approved", statuses.get("APPROVED", 0)],
        ["Total applications pending", statuses.get("PENDING", 0)],
        ["Total applications rejected", statuses.get("REJECTED", 0)],
        ["Total suspended farmers", statuses.get("SUSPENDED", 0)]]}]}


# ------------------------------------------------------------------ 3. BRR


def build_brr(ctx):
    q = ctx.period(Buyer.created_at, ctx.scope(Buyer.apmc_id, Buyer.query)).order_by(Buyer.id)
    rows, statuses = [], Counter()
    for b in q:
        statuses[b.status] += 1
        ids = " / ".join(x for x in (b.pan_masked and f"PAN {b.pan_masked}", b.gstin and f"GSTIN {b.gstin}") if x)
        if not ids:
            k = _kyc("buyer", b.id)
            ids = f"{k.id_type} {k.masked_value}" if k else ""
        validity = (f"{v(b.licence_valid_from)} to {v(b.licence_valid_to)} "
                    f"({'VALID' if b.licence_valid() else 'INVALID/EXPIRED'})") if b.licence_valid_to else "MISSING"
        rows.append([b.buyer_code, b.business_name, b.buyer_type, ids, b.licence_no, validity,
                     _bank_status("buyer", b.id), money(b.credit_limit), b.status,
                     "BLACKLISTED" if b.status == "BLACKLISTED" else "Not blacklisted", _user_name(b.approved_by_id),
                     b.status_reason or ""])
    return {"rows": rows, "sections": [{"title": "Summary", "kind": "kv", "rows": [
        ["Total buyers registered", sum(statuses.values())]] + [[f"Status {k}", n] for k, n in sorted(statuses.items())]}]}


# ------------------------------------------------------------------ 4. DTR


def build_dtr(ctx):
    q = ctx.scope(Transporter.apmc_id, Transporter.query).order_by(Transporter.id)
    rows = []
    for t in q:
        drivers = [d for d in t.drivers if ctx.start <= d.created_at < ctx.end] or list(t.drivers)
        vehicles = list(t.vehicles)
        for d, veh in zip_longest(drivers, vehicles):
            uid = d.uid_masked if d else ""
            status_parts = [f"T:{t.status}"] + ([f"D:{d.status}"] if d else []) + ([f"V:{veh.status}"] if veh else [])
            issues = (veh.document_issues() if veh else []) + ([] if not d or d.documents_valid() else ["DL expired"])
            rows.append([t.code, t.name, d.code if d else "", d.name if d else "", uid, d.dl_number if d else "",
                         _validity(d.dl_valid_to) if d else "", veh.reg_no if veh else "",
                         veh.vehicle_type if veh else "", f"{veh.capacity_kg} kg" if veh else "",
                         _validity(veh.insurance_valid_to) if veh else "", _validity(veh.fitness_valid_to) if veh else "",
                         _validity(veh.permit_valid_to) if veh else "", " ".join(status_parts),
                         "; ".join(issues) or "All documents valid"])
            if not drivers and not vehicles:
                break
    return {"rows": rows}


# ------------------------------------------------------------------ 5. PLR


def build_plr(ctx):
    q = ctx.period(ProduceLot.created_at, ctx.scope(ProduceLot.apmc_id, ProduceLot.query)).order_by(ProduceLot.id)
    rows, by_status = [], Counter()
    for lot in q:
        by_status[lot.status] += 1
        src = str(lot.landholding) if lot.landholding else (lot.source_location.name if lot.source_location
                                                             else lot.source_address or "")
        rows.append([lot.lot_no, lot.farmer.farmer_code, lot.farmer.full_name, lot.commodity.name,
                     lot.variety.name if lot.variety else "", v(lot.declared_qty), lot.unit,
                     lot.grade.code if lot.grade else "", v(lot.harvest_date), src, v(lot.expected_arrival_date),
                     v(lot.actual_arrival_date), lot.status, _user_name(lot.verified_by_id),
                     lot.rejection_reason or ""])
    return {"rows": rows, "sections": [{"title": "Lots by status", "kind": "kv",
                                        "rows": [[k, n] for k, n in sorted(by_status.items())]}]}


# ------------------------------------------------------------------ 6. QIR


def _reading(insp, *codes):
    for c in codes:
        val = insp.reading(c)
        if val is not None:
            return val
    return ""


def build_qir(ctx):
    q = (Inspection.query.join(ProduceLot, Inspection.lot_id == ProduceLot.id))
    q = ctx.period(Inspection.created_at, ctx.scope(ProduceLot.apmc_id, q)).order_by(Inspection.id)
    rows, results = [], Counter()
    for i in q:
        results[i.result or "PENDING"] += 1
        lab = i.lab_tests.order_by(LabTest.id.desc()).first()
        rows.append([i.report_no, i.lot.lot_no,
                     f"{i.lot.commodity.name} / {i.lot.variety.name if i.lot.variety else '-'}", i.lot.farmer.full_name,
                     v(i.gross_weight), v(i.tare_weight), v(i.net_weight), _reading(i, "MOISTURE"),
                     _reading(i, "IMPURITY", "FOREIGN", "TRASH"), _reading(i, "DAMAGE", "BROKEN"),
                     i.final_grade.code if i.final_grade else "", i.result or "", v(i.inspected_at),
                     i.inspector.full_name, lab.lab_ref if lab else "", i.status, (i.remarks or "")[:200]])
    return {"rows": rows, "sections": [
        {"title": "Result summary", "kind": "kv", "rows": [[k, n] for k, n in sorted(results.items())]},
        {"title": "Certification Statement", "kind": "text",
         "text": "Certified that the above produce lot(s) have been inspected and graded according to the "
                 "applicable APMC quality standards."}]}


# ------------------------------------------------------------------ 7. DSR


def build_dsr(ctx):
    q = ctx.period(Seal.created_at, ctx.scope(Seal.apmc_id, Seal.query)).order_by(Seal.id)
    rows = []
    for s in q:
        scans = s.scans.count()
        dup = FraudAlert.query.filter(FraudAlert.entity_type == "seal", FraudAlert.entity_id == s.id,
                                      FraudAlert.anomaly_type.in_(["DUPLICATE_SEAL", "SEAL_MISMATCH"])).first()
        rows.append([s.seal_id, s.lot.lot_no, s.farmer.farmer_code, s.apmc.code,
                     f"{s.encoding} {s.uid_code}" + (f" / tag {s.tag_id}" if s.tag_id else ""), v(s.created_at),
                     s.payload_hash, f"{s.key_id}:{s.signature[:16]}…", s.status, scans,
                     f"FLAGGED ({dup.alert_no}, {dup.status})" if dup else "No duplicates",
                     s.ledger_ref or "", s.issued_by.full_name, s.revocation_reason or "",
                     f"Replaces seal id {s.previous_seal.seal_id}" if s.previous_seal else ""])
    return {"rows": rows}


# ------------------------------------------------------------------ 8. AUR


def build_aur(ctx):
    q = ctx.period(Auction.start_at, ctx.scope(Auction.apmc_id, Auction.query)).order_by(Auction.id)
    rows, annex = [], []
    for a in q:
        valid = a.bids.filter(Bid.status.notin_(["REJECTED", "WITHDRAWN"])).count()
        hb = a.winning_bid or a.highest_bid
        rows.append([a.auction_no, a.lot.lot_no, a.seal.seal_id, a.lot.commodity.name, money(a.opening_price),
                     money(a.reserve_price), v(a.start_at), v(a.end_at), a.bidder_count, valid,
                     money(hb.amount) if hb else "", hb.buyer.business_name if a.winning_bid else "",
                     a.farmer_decision or "PENDING", a.apmc_decision or "PENDING", a.status,
                     a.cancel_reason or a.farmer_reject_reason or a.apmc_remarks or
                     (f"Extended {a.extensions_count}x (anti-sniping)" if a.extensions_count else "")])
        for b in a.bids.order_by(Bid.id):
            annex.append([b.id, a.auction_no, b.buyer.buyer_code, money(b.amount), v(b.created_at),
                          b.status + (" (auto)" if b.is_proxy else "")])
    return {"rows": rows, "sections": [{"title": "Bid History Annexure", "kind": "table",
                                        "columns": ["Bid No.", "Auction", "Buyer ID", "Bid Amount", "Bid Time",
                                                    "Bid Status"], "rows": annex}]}


# ------------------------------------------------------------------ 9. STR


def build_str(ctx):
    q = ctx.period(SaleOrder.created_at, ctx.scope(SaleOrder.apmc_id, SaleOrder.query)).order_by(SaleOrder.id)
    rows = []
    tot = defaultdict(float)
    for o in q:
        pay = o.payment
        rows.append([o.order_no, o.auction.auction_no, o.lot.lot_no, o.farmer.full_name, o.buyer.business_name,
                     o.commodity.name, f"{v(o.quantity)} {o.unit}", money(o.unit_price), money(o.gross_amount),
                     money(o.market_fee), money(o.statutory_charges + o.gst_on_fee), money(o.transport_charges),
                     money(o.handling_charges + o.weighing_charges + o.other_deductions), money(o.farmer_net),
                     v(o.created_at), pay.status if pay else "NOT PAID", o.status])
        if o.status != "CANCELLED":
            for k in ("gross_amount", "market_fee", "farmer_net", "buyer_payable"):
                tot[k] += float(getattr(o, k))
    return {"rows": rows, "sections": [{"title": "Totals (excluding cancelled)", "kind": "kv", "rows": [
        ["Gross sale value", money(tot["gross_amount"])], ["APMC market fee", money(tot["market_fee"])],
        ["Net payable to farmers", money(tot["farmer_net"])], ["Total buyer payable", money(tot["buyer_payable"])]]}]}


# ------------------------------------------------------------------ 10. PSR


def build_psr(ctx):
    q = Payment.query.join(SaleOrder, Payment.order_id == SaleOrder.id)
    q = ctx.period(Payment.created_at, ctx.scope(SaleOrder.apmc_id, q)).order_by(Payment.id)
    rows = []
    summary = defaultdict(lambda: [0.0, 0.0, 0.0, Counter()])
    for p in q:
        o = p.order
        st = {s.beneficiary_type: s for s in o.settlements}
        farmer, apmc, trn = st.get("FARMER"), st.get("APMC"), st.get("TRANSPORTER")
        refunded = sum(float(r.amount) for r in p.refunds.filter(Refund.status == "PROCESSED"))
        overall = ("PAID" if st and all(s.status == "PAID" for s in st.values())
                   else ("ON HOLD" if any(s.status == "ON_HOLD" for s in st.values()) else
                         ("PENDING" if st else "NOT STARTED")))
        rows.append([p.txn_no, o.order_no, o.buyer.business_name, p.method, p.gateway_ref or p.gateway_order_id,
                     money(p.amount) if p.status in ("SUCCESS", "REFUNDED") else 0, v(p.paid_at), p.escrow_status,
                     money(o.farmer_net), v(farmer.paid_at) if farmer else "", money(apmc.net_amount) if apmc else
                     money(o.market_fee + o.statutory_charges + o.gst_on_fee), money(trn.net_amount) if trn else 0,
                     money(refunded), "RECONCILED" if p.reconciled else "PENDING", overall,
                     p.failure_reason or (farmer.hold_reason if farmer and farmer.hold_reason else "")])
        for s in o.settlements:
            agg = summary[s.beneficiary_type]
            agg[0] += float(s.gross_amount)
            agg[1] += float(s.deductions or 0)
            agg[2] += float(s.net_amount)
            agg[3][s.status] += 1
    srows = [[b, money(a[0]), money(a[1]), money(a[2]), ", ".join(f"{k}:{n}" for k, n in a[3].items())]
             for b, a in sorted(summary.items())]
    return {"rows": rows, "sections": [{"title": "Settlement Summary", "kind": "table",
                                        "columns": ["Beneficiary", "Gross Amount", "Deductions", "Net Settlement",
                                                    "Status"], "rows": srows}]}


# ------------------------------------------------------------------ 11. TDR


def build_tdr(ctx):
    q = Shipment.query.join(SaleOrder, Shipment.order_id == SaleOrder.id)
    q = ctx.period(Shipment.created_at, ctx.scope(SaleOrder.apmc_id, q)).order_by(Shipment.id)
    rows = []
    for s in q:
        scan = (SealScan.query.filter(SealScan.shipment_id == s.id, SealScan.scan_type.in_(["PICKUP", "GATE"]))
                .order_by(SealScan.id.desc()).first())
        pay = s.order.payment
        rows.append([s.shipment_no, s.order.order_no, s.lot.lot_no, s.seal.seal_id, s.transporter.name, s.driver.name,
                     "VALID" if s.driver.documents_valid() else "EXPIRED", s.vehicle.reg_no,
                     ", ".join(s.vehicle.document_issues()) or "VALID", v(s.dispatched_at),
                     s.gate.name if s.gate else "", scan.result if scan else "NOT SCANNED",
                     "AUTHORIZED" if pay and pay.status == "SUCCESS" else "NOT AUTHORIZED",
                     "APPROVED" if s.dispatched_at else ("BLOCKED" if s.status == "PICKUP_VERIFIED" else "PENDING"),
                     _user_name(s.dispatch_authorized_by_id), s.cancel_reason or s.status])
    return {"rows": rows}


# ------------------------------------------------------------------ 12. ITR


def build_itr(ctx):
    q = Shipment.query.join(SaleOrder, Shipment.order_id == SaleOrder.id)
    if ctx.params.get("shipment"):
        q = q.filter(Shipment.shipment_no == ctx.params["shipment"])
    else:
        q = ctx.period(Shipment.dispatched_at, ctx.scope(SaleOrder.apmc_id, q))
    rows, annex = [], []
    for s in q.order_by(Shipment.id):
        checkpoints = s.events.filter(ShipmentEvent.event_type == "CHECKPOINT").count()
        route = "OFF ROUTE" if s.deviation_count else "ON ROUTE"
        rows.append([s.shipment_no, s.seal.seal_id, s.vehicle.reg_no, s.driver.name, s.origin_label,
                     s.destination_label, v(s.dispatched_at),
                     f"{s.last_lat:.5f}, {s.last_lng:.5f}" if s.last_lat is not None else "", v(s.last_ping_at), route,
                     checkpoints, s.deviation_count or 0, "DELAYED" if s.is_delayed else "ON TIME",
                     v(s.expected_delivery_at), s.status])
        for p in s.points.order_by(TrackingPoint.id):
            annex.append([s.shipment_no, v(p.recorded_at), p.lat, p.lng, f"{p.remaining_km or 0} km to go",
                          f"GPS ({p.source})", "DEVIATION" if (p.deviation_km or 0) > 10 else "OK"])
        for e in s.events.filter(ShipmentEvent.event_type.in_(["CHECKPOINT", "GATE_OUT", "DELIVERY_SCAN",
                                                                "PICKUP_SCAN", "DEVIATION", "DELAY"])):
            annex.append([s.shipment_no, v(e.created_at), e.lat or "", e.lng or "", e.location_label or "",
                          e.event_type, e.validation or ""])
    annex.sort(key=lambda r: (r[0], r[1]))
    return {"rows": rows, "sections": [{"title": "Tracking Annexure", "kind": "table",
                                        "columns": ["Shipment", "Date and Time", "Latitude", "Longitude", "Location",
                                                    "Event Type", "Validation Result"], "rows": annex[:3000]}]}


# ------------------------------------------------------------------ 13. DLR


def build_dlr(ctx):
    q = Delivery.query.join(SaleOrder, Delivery.order_id == SaleOrder.id)
    q = ctx.period(Delivery.created_at, ctx.scope(SaleOrder.apmc_id, q)).order_by(Delivery.id)
    rows = []
    for d in q:
        s = d.shipment
        rows.append([d.pod_no, s.shipment_no, s.lot.lot_no, s.seal.seal_id, d.order.buyer.business_name,
                     d.receiver_name or "", s.destination_label, v(d.delivered_at),
                     f"{v(d.delivered_qty)} {d.order.unit}" if d.delivered_qty is not None else "",
                     "VALID" if d.seal_scan_ok else "INVALID", "OK" if d.quality_ok else
                     ("NOT OK" if d.quality_ok is False else ""), "VERIFIED" if d.otp_verified else "NOT VERIFIED",
                     (d.pod_hash or "")[:16], f"DOC#{d.photo_document_id}" if d.photo_document_id else "",
                     d.status, f"{d.discrepancy_type}: {d.discrepancy_details}" if d.discrepancy_type else "",
                     d.quality_remarks or ""])
    return {"rows": rows}


# ------------------------------------------------------------------ 14. SLR

STANDARD_LIFECYCLE = ("Generated → Verified → Activated → Listed → Auctioned → Sold → Payment Authorized → "
                      "Dispatched → In Transit → Delivered → Completed")


def build_slr(ctx):
    seal = Seal.query.filter_by(seal_id=ctx.params.get("seal")).first() if ctx.params.get("seal") else None
    if seal is None:
        from app.services.errors import ValidationError

        raise ValidationError("Seal lifecycle report requires a valid Seal ID")
    rows = []
    for n, e in enumerate(seal.events.order_by(SealEvent.id), start=1):
        actor = f"{e.actor.full_name} ({e.actor_role})" if e.actor else (e.actor_role or "system")
        loc = e.location_label or (f"{e.lat:.5f}, {e.lng:.5f}" if e.lat is not None else "")
        rows.append([n, e.event_type, e.from_status or "", e.to_status or "", actor, loc, v(e.created_at),
                     (e.validation or "OK") + (f" · ledger #{e.ledger_entry.seq}" if e.ledger_entry else "")])
    ledger = LedgerEntry.query.filter_by(entity_ref=seal.seal_id).count()
    return {"rows": rows, "columns": ["Event No.", "Event Type", "Previous Status", "New Status", "User/Actor",
                                      "Location", "Date and Time", "Validation"],
            "no_serial": True,
            "sections": [{"title": "Seal", "kind": "kv", "rows": [
                ["Seal ID", seal.seal_id], ["Produce Lot", seal.lot.lot_no], ["Current status", seal.status],
                ["Payload hash", seal.payload_hash], ["Ledger anchors", ledger]]},
                {"title": "Standard Lifecycle", "kind": "text", "text": STANDARD_LIFECYCLE}]}


# ------------------------------------------------------------------ 15. FAR

COMMON_ANOMALIES = [("DUPLICATE_SEAL", "Duplicate digital seal"), ("ABNORMAL_BIDDING", "Abnormal bidding"),
                    ("SUSPICIOUS_PAYMENT", "Suspicious payment"), ("ROUTE_DEVIATION", "Route deviation"),
                    ("REPEATED_DELIVERY_SCAN", "Repeated delivery scan"),
                    ("UNAUTHORIZED_CHANGE", "Unauthorized data modification"),
                    ("EXPIRED_DOCUMENTS", "Expired driver or vehicle documents"),
                    ("SEAL_MISMATCH", "Seal and produce mismatch")]


def build_far(ctx):
    q = FraudAlert.query
    if ctx.apmc is not None:
        q = q.filter((FraudAlert.apmc_id == ctx.apmc.id) | (FraudAlert.apmc_id.is_(None)))
    q = ctx.period(FraudAlert.created_at, q).order_by(FraudAlert.id)
    rows, counts = [], Counter()
    for a in q:
        counts[a.anomaly_type] += 1
        rows.append([a.alert_no, v(a.created_at), a.entity_type, a.entity_ref or a.entity_id,
                     a.anomaly_type.replace("_", " ").title(), a.risk_score, a.detection_method, a.model_version or "",
                     a.description, a.recommended_action or "", a.status,
                     a.reviewed_by.full_name if a.reviewed_by else "", a.decision or "", v(a.closed_at)])
    srows = [[label, counts.get(code, 0)] for code, label in COMMON_ANOMALIES]
    srows += [[k.replace("_", " ").title(), n] for k, n in counts.items() if k not in dict(COMMON_ANOMALIES)]
    return {"rows": rows, "sections": [{"title": "Common Anomaly Types", "kind": "kv", "rows": srows}]}


# ------------------------------------------------------------------ 16. GRR


def build_grr(ctx):
    q = Grievance.query
    if ctx.apmc is not None:
        q = q.filter((Grievance.apmc_id == ctx.apmc.id) | (Grievance.apmc_id.is_(None)))
    q = ctx.period(Grievance.created_at, q).order_by(Grievance.id)
    rows = []
    for g in q:
        inv = g.notes.filter_by(note_type="INVESTIGATION").count()
        docs = Document.query.filter_by(owner_type="grievance", owner_id=g.id).count()
        rows.append([g.grievance_no, g.complainant.full_name, g.stakeholder_type,
                     g.related_ref or (f"{g.related_type} #{g.related_id}" if g.related_type else ""), g.category,
                     v(g.created_at), g.description[:300], g.priority,
                     g.assigned_officer.full_name if g.assigned_officer else "", f"{inv} investigation note(s)", docs,
                     (g.resolution + ": " if g.resolution else "") + (g.decision or ""), v(g.resolved_at),
                     g.appeal_status or "", g.status + (" (SLA BREACHED)" if g.sla_breached else "")])
    return {"rows": rows}


# ------------------------------------------------------------------ 17. CRR


def build_crr(ctx):
    q = ctx.period(ComplianceCheck.checked_at, ctx.scope(ComplianceCheck.apmc_id, ComplianceCheck.query))
    rows, res = [], Counter()
    for c in q.order_by(ComplianceCheck.id):
        res[c.result] += 1
        rows.append([c.check_no, ctx.apmc.name if ctx.apmc else "", f"{c.entity_type} {c.entity_ref or c.entity_id}",
                     f"{c.rule.code} - {c.rule.name}", v(c.checked_at), c.result, c.violation_type or "",
                     c.severity or "", c.corrective_action or "",
                     c.responsible_officer.full_name if c.responsible_officer else "", v(c.due_date),
                     c.closure_status or "", c.details or ""])
    total = sum(res.values())
    return {"rows": rows, "sections": [{"title": "Compliance summary", "kind": "kv", "rows": [
        ["Checks performed", total], ["Passed", res.get("PASS", 0)], ["Failed", res.get("FAIL", 0)],
        ["Compliance rate", f"{(100 * res.get('PASS', 0) / total):.1f}%" if total else "-"]]}]}


# ------------------------------------------------------------------ 18. ATR


def build_atr(ctx):
    q = AuditLog.query
    if ctx.apmc is not None:
        q = q.filter((AuditLog.apmc_id == ctx.apmc.id) | (AuditLog.apmc_id.is_(None)))
    q = ctx.period(AuditLog.created_at, q).order_by(AuditLog.id)
    limit = int(ctx.params.get("limit") or 5000)
    rows = []
    for a in q.limit(limit):
        rows.append([a.event_id, a.user_id or "", a.user_role or "", a.action,
                     a.entity_type or "", a.entity_id or "", (a.old_value_hash or "")[:16],
                     (a.new_value_hash or "")[:16], v(a.created_at), a.ip or "", (a.user_agent or "")[:60],
                     a.apmc_id or "", a.result, a.remarks or ""])
    from app.services import audit_service

    ok, checked, broken = audit_service.verify_chain()
    return {"rows": rows, "sections": [
        {"title": "Integrity", "kind": "kv", "rows": [
            ["Hash chain verification", "INTACT" if ok else f"BROKEN at row {broken}"], ["Rows verified", checked],
            ["Rows in report", len(rows)]]},
        {"title": "Note", "kind": "text", "text": "The audit trail is append-only. Database triggers and "
                                                  "application guards refuse modification or deletion."}]}


# ------------------------------------------------------------------ 19. DMS


def dms_indicators(ctx):
    from app.models import KycVerification as _K  # noqa: F401

    def cnt(q):
        return q.count()

    lots = ctx.scope(ProduceLot.apmc_id, ProduceLot.query)
    orders = ctx.scope(SaleOrder.apmc_id, SaleOrder.query)
    farmers = ctx.period(Farmer.created_at, ctx.scope(Farmer.apmc_id, Farmer.query))
    arrived = ctx.period(ProduceLot.created_at, lots)
    insp = ctx.period(Inspection.created_at, ctx.scope(ProduceLot.apmc_id,
                                                       Inspection.query.join(ProduceLot,
                                                                             Inspection.lot_id == ProduceLot.id)))
    seals = ctx.period(Seal.created_at, ctx.scope(Seal.apmc_id, Seal.query))
    auctions = ctx.period(Auction.closed_at, ctx.scope(Auction.apmc_id, Auction.query))
    bids = ctx.period(Bid.created_at, ctx.scope(Auction.apmc_id, Bid.query.join(Auction, Bid.auction_id == Auction.id)))
    sales = ctx.period(SaleOrder.created_at, orders).filter(SaleOrder.status != "CANCELLED")
    settled = ctx.period(Settlement.paid_at, ctx.scope(SaleOrder.apmc_id, Settlement.query.join(
        SaleOrder, Settlement.order_id == SaleOrder.id))).filter(Settlement.status == "PAID")
    ship = Shipment.query.join(SaleOrder, Shipment.order_id == SaleOrder.id)
    dispatched = ctx.period(Shipment.dispatched_at, ctx.scope(SaleOrder.apmc_id, ship))
    delivered = ctx.period(Shipment.delivered_at, ctx.scope(SaleOrder.apmc_id, ship))
    griev = Grievance.query.filter(Grievance.status.notin_(["CLOSED", "REJECTED"]))
    if ctx.apmc is not None:
        griev = griev.filter((Grievance.apmc_id == ctx.apmc.id) | (Grievance.apmc_id.is_(None)))
    alerts = ctx.period(FraudAlert.created_at, FraudAlert.query)
    qty_total = sum(float(lot.quantity or 0) for lot in arrived)
    return [
        ["Farmers Registered Today", cnt(farmers)],
        ["Produce Lots Arrived", cnt(arrived)],
        ["Total Quantity Received", f"{qty_total:,.3f} QTL"],
        ["Lots Inspected", cnt(insp.filter(Inspection.status == "APPROVED"))],
        ["Digital Seals Generated", cnt(seals)],
        ["Auctions Conducted", cnt(auctions)],
        ["Total Bids Received", cnt(bids)],
        ["Sales Completed", cnt(sales)],
        ["Gross Transaction Value", money(sum(float(o.gross_amount) for o in sales))],
        ["Payments Settled", money(sum(float(s.net_amount) for s in settled))],
        ["Shipments Dispatched", cnt(dispatched)],
        ["Deliveries Completed", cnt(delivered)],
        ["Open Grievances", cnt(griev)],
        ["Fraud Alerts", cnt(alerts)],
    ]


def build_dms(ctx):
    return {"rows": dms_indicators(ctx), "columns": ["Indicator", "Value"]}


# ------------------------------------------------------------------ 20. MIS


def build_mis(ctx):
    ind = dict(dms_indicators(ctx))
    lots = ctx.period(ProduceLot.created_at, ctx.scope(ProduceLot.apmc_id, ProduceLot.query)).all()
    orders = ctx.period(SaleOrder.created_at, ctx.scope(SaleOrder.apmc_id, SaleOrder.query)).all()
    live_orders = [o for o in orders if o.status != "CANCELLED"]
    farmers_all = ctx.scope(Farmer.apmc_id, Farmer.query)
    buyers_all = ctx.scope(Buyer.apmc_id, Buyer.query)
    insp = ctx.period(Inspection.created_at, ctx.scope(ProduceLot.apmc_id, Inspection.query.join(
        ProduceLot, Inspection.lot_id == ProduceLot.id))).filter(Inspection.status == "APPROVED").all()
    fails = sum(1 for i in insp if i.result == "FAIL")
    by_comm = defaultdict(lambda: [0, 0.0])
    for lot in lots:
        by_comm[lot.commodity.name][0] += 1
        by_comm[lot.commodity.name][1] += float(lot.quantity or 0)
    price = defaultdict(list)
    for o in live_orders:
        price[o.commodity.name].append(float(o.unit_price))
    buyer_val = Counter()
    for o in live_orders:
        buyer_val[o.buyer.business_name] += float(o.gross_amount)
    settle_hours = []
    for o in live_orders:
        farmer_st = [s for s in o.settlements if s.beneficiary_type == "FARMER" and s.paid_at]
        if farmer_st:
            settle_hours.append((farmer_st[0].paid_at - o.created_at).total_seconds() / 3600)
    ships = Shipment.query.join(SaleOrder, Shipment.order_id == SaleOrder.id)
    ships = ctx.period(Shipment.created_at, ctx.scope(SaleOrder.apmc_id, ships)).all()
    delivered = [s for s in ships if s.delivered_at]
    on_time = [s for s in delivered if s.expected_delivery_at and s.delivered_at <= s.expected_delivery_at +
               timedelta(hours=1)]
    alerts = ctx.period(FraudAlert.created_at, FraudAlert.query).all()
    griev = ctx.period(Grievance.created_at, Grievance.query).all()
    checks = ctx.period(ComplianceCheck.checked_at, ctx.scope(ComplianceCheck.apmc_id, ComplianceCheck.query)).all()
    revenue = sum(float(o.market_fee + o.statutory_charges + o.gst_on_fee) for o in live_orders)
    gtv = sum(float(o.gross_amount) for o in live_orders)
    pass_rate = (100 * sum(1 for c in checks if c.result == "PASS") / len(checks)) if checks else None
    rej_rate = (100 * fails / len(insp)) if insp else 0

    recs = []
    if rej_rate > 15:
        recs.append(f"Quality rejection rate is {rej_rate:.1f}% — schedule farmer awareness on drying/cleaning.")
    if settle_hours and fmean(settle_hours) > 72:
        recs.append(f"Average farmer settlement time {fmean(settle_hours):.0f} h exceeds 72 h — review delivery "
                    "confirmation and payout holds.")
    if delivered and len(on_time) / len(delivered) < 0.8:
        recs.append("On-time delivery below 80% — review transporter performance and route planning.")
    open_alerts = [a for a in alerts if a.status in ("OPEN", "UNDER_REVIEW", "ESCALATED")]
    if open_alerts:
        recs.append(f"{len(open_alerts)} fraud alert(s) still open — complete human review.")
    breached = [g for g in griev if g.sla_breached]
    if breached:
        recs.append(f"{len(breached)} grievance(s) breached SLA — assign additional officers.")
    if pass_rate is not None and pass_rate < 90:
        recs.append(f"Compliance pass rate {pass_rate:.1f}% — follow up show-cause notices and corrective actions.")
    if len(buyer_val) and gtv and buyer_val.most_common(1)[0][1] / gtv > 0.5:
        recs.append("A single buyer accounts for over 50% of value — encourage wider buyer participation.")
    if not recs:
        recs.append("All monitored indicators are within thresholds. Continue routine supervision.")

    sections = [
        {"title": "1. Executive summary", "kind": "kv", "rows": [
            ["Gross transaction value", money(gtv)], ["Sales completed", len(live_orders)],
            ["Produce lots registered", len(lots)], ["APMC revenue", money(revenue)],
            ["Fraud alerts", len(alerts)], ["Grievances received", len(griev)]]},
        {"title": "2. Farmer participation", "kind": "kv", "rows": [
            ["Registered farmers (total)", farmers_all.count()],
            ["Approved farmers", farmers_all.filter_by(status="APPROVED").count()],
            ["New registrations in period", ind["Farmers Registered Today"]],
            ["Farmers who sold in period", len({o.farmer_id for o in live_orders})]]},
        {"title": "3. Commodity arrival analysis", "kind": "table", "columns": ["Commodity", "Lots", "Quantity (QTL)"],
         "rows": [[k, a[0], round(a[1], 3)] for k, a in sorted(by_comm.items())]},
        {"title": "4. Quality and rejection analysis", "kind": "kv", "rows": [
            ["Inspections approved", len(insp)], ["Failed inspections", fails], ["Rejection rate", f"{rej_rate:.1f}%"]]},
        {"title": "5. Auction and price trends", "kind": "table",
         "columns": ["Commodity", "Sales", "Min price", "Avg price", "Max price"],
         "rows": [[k, len(p), min(p), round(fmean(p), 2), max(p)] for k, p in sorted(price.items())]},
        {"title": "6. Buyer participation", "kind": "table", "columns": ["Buyer", "Purchase value"],
         "rows": [[b, money(val)] for b, val in buyer_val.most_common(10)] +
                 [["Approved buyers (total)", buyers_all.filter_by(status="APPROVED").count()]]},
        {"title": "7. Transaction volume and value", "kind": "kv", "rows": [
            ["Orders", len(orders)], ["Cancelled", len(orders) - len(live_orders)],
            ["Quantity sold (QTL)", round(sum(float(o.quantity) for o in live_orders), 3)],
            ["Gross value", money(gtv)]]},
        {"title": "8. Payment settlement performance", "kind": "kv", "rows": [
            ["Orders settled", sum(1 for o in live_orders if o.status == "SETTLED")],
            ["Average farmer settlement time (hours)", round(fmean(settle_hours), 1) if settle_hours else "-"],
            ["Settlements on hold", sum(1 for o in live_orders for s in o.settlements if s.status == "ON_HOLD")]]},
        {"title": "9. Transport and delivery performance", "kind": "kv", "rows": [
            ["Shipments", len(ships)], ["Delivered", len(delivered)],
            ["On-time delivery", f"{100 * len(on_time) / len(delivered):.1f}%" if delivered else "-"],
            ["Route deviations", sum(s.deviation_count or 0 for s in ships)]]},
        {"title": "10. Fraud and anomaly analysis", "kind": "table", "columns": ["Anomaly type", "Alerts"],
         "rows": [[k.replace("_", " ").title(), n] for k, n in Counter(a.anomaly_type for a in alerts).items()]},
        {"title": "11. Grievance status", "kind": "table", "columns": ["Status", "Count"],
         "rows": [[k, n] for k, n in Counter(g.status for g in griev).items()]},
        {"title": "12. Compliance status", "kind": "kv", "rows": [
            ["Checks", len(checks)], ["Pass rate", f"{pass_rate:.1f}%" if pass_rate is not None else "-"]]},
        {"title": "13. APMC revenue", "kind": "kv", "rows": [
            ["Market fee", money(sum(float(o.market_fee) for o in live_orders))],
            ["Supervision cess", money(sum(float(o.statutory_charges) for o in live_orders))],
            ["GST on fee", money(sum(float(o.gst_on_fee) for o in live_orders))], ["Total", money(revenue)]]},
        {"title": "14. Recommendations and corrective actions", "kind": "table", "columns": ["#", "Recommendation"],
         "rows": [[i + 1, r] for i, r in enumerate(recs)]},
    ]
    rows = [[s["title"].split(". ", 1)[1], "see section"] for s in sections]
    return {"rows": rows, "columns": ["Section", "Detail"], "sections": sections}


# ------------------------------------------------------------------ 21. FPS


def fps_fields(o):
    farmer_st = next((s for s in o.settlements if s.beneficiary_type == "FARMER"), None)
    return [
        ["Farmer ID", o.farmer.farmer_code], ["Farmer Name", o.farmer.full_name], ["Sale Order Number", o.order_no],
        ["Produce Lot ID", o.lot.lot_no], ["Commodity", o.commodity.name], ["Quantity Sold", f"{v(o.quantity)} {o.unit}"],
        ["Final Price", money(o.unit_price)], ["Gross Amount", money(o.gross_amount)],
        ["Market Fee", money(0)],  # paid by buyer; shown for transparency
        ["Other Deductions", money(o.handling_charges + o.weighing_charges + o.other_deductions)],
        ["Net Amount", money(o.farmer_net)],
        ["Payment Reference", farmer_st.payout_ref if farmer_st else ""],
        ["Payment Date", v(farmer_st.paid_at) if farmer_st else ""],
        ["Settlement Status", farmer_st.status if farmer_st else "NOT YET DUE"],
    ]


def build_fps(ctx):
    from app.services.errors import ValidationError

    if ctx.params.get("order"):
        o = SaleOrder.query.filter_by(order_no=ctx.params["order"]).first()
        if o is None:
            raise ValidationError("Sale order not found")
        return {"rows": fps_fields(o), "columns": ["Field", "Value"], "no_serial": True,
                "sections": [{"title": "Deduction details", "kind": "kv", "rows": [
                    ["Handling (hamali)", money(o.handling_charges)], ["Weighing", money(o.weighing_charges)],
                    ["Other", money(o.other_deductions)],
                    ["Market fee & cess (paid by buyer)", money(o.market_fee + o.statutory_charges)]]}]}
    farmer = Farmer.query.filter_by(farmer_code=ctx.params.get("farmer")).first() if ctx.params.get("farmer") else None
    if farmer is None:
        raise ValidationError("Farmer Payment Statement requires an order number or farmer ID")
    q = ctx.period(SaleOrder.created_at, SaleOrder.query.filter(SaleOrder.farmer_id == farmer.id,
                                                                 SaleOrder.status != "CANCELLED"))
    rows = []
    for o in q.order_by(SaleOrder.id):
        f = dict(fps_fields(o))
        rows.append([o.order_no, o.lot.lot_no, o.commodity.name, f["Quantity Sold"], f["Final Price"],
                     f["Gross Amount"], f["Other Deductions"], f["Net Amount"], f["Payment Reference"],
                     f["Payment Date"], f["Settlement Status"]])
    return {"rows": rows, "columns": ["Sale Order Number", "Produce Lot ID", "Commodity", "Quantity Sold",
                                      "Final Price", "Gross Amount", "Deductions", "Net Amount", "Payment Reference",
                                      "Payment Date", "Settlement Status"],
            "sections": [{"title": "Farmer", "kind": "kv", "rows": [
                ["Farmer ID", farmer.farmer_code], ["Farmer Name", farmer.full_name],
                ["Total net received", money(sum(r[7] for r in rows if r[10] == "PAID"))],
                ["Total net pending", money(sum(r[7] for r in rows if r[10] != "PAID"))]]}]}


# ------------------------------------------------------------------ registry


@dataclass
class ReportDef:
    code: str
    title: str
    group: str
    columns: list
    builder: object
    params: list = field(default_factory=list)  # [(name, label, required)]
    landscape: bool = False
    purpose: str = ""
    file_code: str = ""


C = ReportDef
REPORTS = {r.code: r for r in [
    C("FRR", "Farmer Registration and Verification Report", "Registration",
      ["Farmer ID", "Farmer Name", "Government UID Type", "Masked Government UID", "Mobile Number",
       "Village, Taluka, District", "Landholding Area", "Bank Verification Status", "Document Verification Status",
       "APMC Registration Number", "Registration Date", "Verification Status", "Verified By", "Remarks"],
      build_frr, landscape=True, file_code="FARMER_REG",
      purpose="Farmer registration, government UID verification, landholding, bank details and APMC approval status."),
    C("BRR", "Buyer/Trader Registration Report", "Registration",
      ["Buyer ID", "Buyer/Business Name", "Buyer Type", "Masked Government UID/PAN/GSTIN", "APMC Licence Number",
       "Licence Validity", "Bank Verification Status", "Credit Limit", "Registration Status", "Blacklist Status",
       "Approved By", "Remarks"], build_brr, landscape=True, file_code="BUYER_REG",
      purpose="Registration and licence status of buyers and traders authorized to participate in APMC auctions."),
    C("DTR", "Driver and Transporter Verification Report", "Registration",
      ["Transporter ID", "Transporter Name", "Driver ID", "Driver Name", "Masked Government UID",
       "Driving Licence Number", "Licence Validity", "Vehicle Registration Number", "Vehicle Type",
       "Vehicle Capacity", "Insurance Validity", "Fitness Validity", "Transport Permit Validity",
       "Verification Status", "Remarks"], build_dtr, landscape=True, file_code="DRIVER_TRANSPORTER",
      purpose="Transporter, driver, vehicle, permit and document-verification information."),
    C("PLR", "Produce Lot Registration Report", "Produce & Quality",
      ["Produce Lot ID", "Farmer ID", "Farmer Name", "Commodity", "Variety", "Declared Quantity", "Unit",
       "Quality Grade", "Harvest Date", "Source Landholding", "Expected Arrival Date", "Actual Arrival Date",
       "Lot Status", "APMC Officer", "Remarks"], build_plr, landscape=True, file_code="PRODUCE_LOT",
      purpose="Details of agricultural produce lots registered by farmers."),
    C("QIR", "Quality and Weighment Inspection Report", "Produce & Quality",
      ["Inspection Report Number", "Produce Lot ID", "Commodity and Variety", "Farmer Name", "Gross Weight",
       "Tare Weight", "Net Weight", "Moisture Percentage", "Impurity Percentage", "Damage Percentage",
       "Quality Grade", "Test Result", "Inspection Date", "Inspector Name", "Laboratory Reference",
       "Approval Status", "Remarks"], build_qir, landscape=True, file_code="QUALITY_INSPECTION",
      purpose="Physical inspection, quality testing, grading and weighment of agricultural produce."),
    C("DSR", "Digital Produce Seal Generation Report", "Seal",
      ["Seal ID", "Produce Lot ID", "Farmer ID", "APMC ID", "QR/UID Reference", "Seal Generation Date",
       "Cryptographic Hash Reference", "Digital-Signature Reference", "Current Seal Status", "Total Validation Scans",
       "Duplicate Scan Status", "Blockchain Reference", "Issued By", "Revocation Reason, if any", "Remarks"],
      build_dsr, landscape=True, file_code="DIGITAL_SEAL",
      purpose="Digital-seal generation, activation, validation, reissue or revocation."),
    C("SLR", "Digital Seal Lifecycle Report", "Seal",
      ["Event No.", "Event Type", "Previous Status", "New Status", "User/Actor", "Location", "Date and Time",
       "Validation"], build_slr, params=[("seal", "Seal ID", True)], landscape=True, file_code="SEAL_LIFECYCLE",
      purpose="Every lifecycle event linked with the Digital Produce Seal."),
    C("AUR", "Auction and Bidding Report", "Market",
      ["Auction Number", "Produce Lot ID", "Seal ID", "Commodity", "Opening Price", "Reserve Price",
       "Auction Start Time", "Auction End Time", "Number of Bidders", "Number of Valid Bids", "Highest Bid",
       "Winning Buyer", "Farmer Acceptance Status", "APMC Approval Status", "Auction Result", "Remarks"],
      build_aur, landscape=True, file_code="AUCTION_REPORT",
      purpose="Auction details, registered bidders, bid history, winning bid and auction result."),
    C("STR", "Sale Transaction Report", "Market",
      ["Sale Order Number", "Auction Number", "Produce Lot ID", "Farmer Name", "Buyer Name", "Commodity",
       "Quantity Sold", "Unit Price", "Gross Sale Amount", "APMC Market Fee", "Statutory Charges",
       "Transport Charges", "Other Deductions", "Net Amount Payable to Farmer", "Transaction Date",
       "Payment Status", "Order Status"], build_str, landscape=True, file_code="SALE_TRANSACTION",
      purpose="Finalized sale between the farmer and buyer."),
    C("PSR", "Payment and Settlement Report", "Market",
      ["Payment Transaction ID", "Sale Order Number", "Buyer Name", "Payment Method", "Bank/Gateway Reference",
       "Amount Received", "Payment Date", "Escrow/Hold Status", "Farmer Payable Amount", "Farmer Payment Date",
       "APMC Fee", "Transporter Payment", "Refund Amount", "Reconciliation Status", "Settlement Status", "Remarks"],
      build_psr, landscape=True, file_code="PAYMENT_SETTLEMENT",
      purpose="Payments received from buyers and settlements made to farmers, APMC and transporters."),
    C("FPS", "Farmer Payment Statement", "Market", ["Field", "Value"], build_fps,
      params=[("order", "Sale Order Number", False), ("farmer", "Farmer ID", False)], file_code="FARMER_PAYMENT",
      purpose="Statement provided to the farmer after transaction settlement."),
    C("TDR", "Transport Assignment and Dispatch Report", "Logistics",
      ["Shipment Number", "Sale Order Number", "Produce Lot ID", "Seal ID", "Transporter Name", "Driver Name",
       "Driving Licence Status", "Vehicle Registration Number", "Vehicle Document Status", "Dispatch Date and Time",
       "APMC Gate", "Seal Validation Result", "Payment Authorization Status", "Dispatch Approval", "Approved By",
       "Remarks"], build_tdr, landscape=True, file_code="TRANSPORT_DISPATCH",
      purpose="Assignment and dispatch authorization of a transport consignment."),
    C("ITR", "In-Transit Tracking Report", "Logistics",
      ["Shipment Number", "Seal ID", "Vehicle Number", "Driver Name", "Origin", "Destination", "Dispatch Time",
       "Current Location", "Last GPS Update", "Route Status", "Checkpoint Scans", "Route Deviations",
       "Delay Status", "Expected Delivery Time", "Shipment Status"], build_itr,
      params=[("shipment", "Shipment Number (optional)", False)], landscape=True, file_code="IN_TRANSIT",
      purpose="Complete movement history of a produce consignment."),
    C("DLR", "Delivery and Proof-of-Delivery Report", "Logistics",
      ["Delivery Report Number", "Shipment Number", "Produce Lot ID", "Seal ID", "Buyer Name", "Receiver Name",
       "Delivery Location", "Delivery Date and Time", "Delivered Quantity", "Seal Validation Result",
       "Quality Confirmation", "OTP Verification", "Signature Reference", "Photograph Reference",
       "Delivery Status", "Discrepancy, if any", "Remarks"], build_dlr, landscape=True, file_code="DELIVERY",
      purpose="Verifies delivery of sealed produce to the authorized purchaser."),
    C("FAR", "Fraud and Anomaly Detection Report", "Governance",
      ["Alert ID", "Alert Date and Time", "Entity Type", "Entity ID", "Anomaly Type", "Risk Score",
       "Detection Method", "AI Model Version", "Description", "Recommended Action", "Investigation Status",
       "Reviewed By", "Final Decision", "Closure Date"], build_far, landscape=True, file_code="FRAUD_ALERT",
      purpose="Suspected fraudulent or unusual system activity."),
    C("GRR", "Grievance and Dispute Report", "Governance",
      ["Grievance Number", "Complainant Name", "Stakeholder Type", "Related Lot/Order/Shipment",
       "Complaint Category", "Complaint Date", "Description", "Priority", "Assigned Officer",
       "Investigation Details", "Supporting Documents", "Decision", "Resolution Date", "Appeal Status",
       "Current Status"], build_grr, landscape=True, file_code="GRIEVANCE",
      purpose="Complaints and their resolution."),
    C("CRR", "APMC Compliance Report", "Governance",
      ["Compliance Check Number", "APMC Name", "Entity Checked", "Rule/Requirement", "Check Date",
       "Compliance Result", "Violation Type", "Severity", "Corrective Action", "Responsible Officer", "Due Date",
       "Closure Status", "Remarks"], build_crr, landscape=True, file_code="COMPLIANCE",
      purpose="Evidence of compliance with APMC policies and regulatory requirements."),
    C("ATR", "Audit Trail Report", "Governance",
      ["Audit Event ID", "User ID", "User Role", "Action Performed", "Entity Type", "Entity ID",
       "Previous Value Hash", "New Value Hash", "Date and Time", "IP Address", "Device Reference",
       "APMC Location", "Result", "Remarks"], build_atr, landscape=True, file_code="AUDIT_TRAIL",
      purpose="All sensitive user and system actions (append-only)."),
    C("DMS", "Daily APMC Market Summary Report", "Management", ["Indicator", "Value"], build_dms,
      file_code="DAILY_MARKET_SUMMARY", purpose="Daily operational summary for APMC authorities."),
    C("MIS", "Monthly Management Information System Report", "Management", ["Section", "Detail"], build_mis,
      file_code="MONTHLY_MIS", purpose="Operational, financial and policy-level monthly information."),
]}

GROUPS = ["Registration", "Produce & Quality", "Seal", "Market", "Logistics", "Governance", "Management"]
STATUS_CODES = ["DRAFT", "UNDER_REVIEW", "VERIFIED", "APPROVED", "REJECTED", "FINAL", "CANCELLED", "ARCHIVED"]
EXPORT_FORMATS = {"pdf": "PDF (official submission & printing)", "qrpdf": "QR-verifiable PDF (official reports)",
                  "xlsx": "XLSX (analysis)", "csv": "CSV (data exchange)", "json": "JSON (API integration)",
                  "html": "HTML (dashboard display)"}


def commodities_for_analytics():
    return Commodity.query.filter_by(active=True).all()


__all__ = ["REPORTS", "GROUPS", "STATUS_CODES", "EXPORT_FORMATS", "ReportContext", "ReportDef", "v", "money",
           "func"]

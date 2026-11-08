"""Module 22 (UI) - Reports, Dashboard & Analytics."""
from collections import Counter, defaultdict
from datetime import date, timedelta

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import (
    Apmc,
    Commodity,
    FraudAlert,
    ProduceLot,
    ReportRecord,
    SaleOrder,
    Shipment,
)
from app.reports.definitions import EXPORT_FORMATS, GROUPS, REPORTS, STATUS_CODES
from app.services import report_service
from app.utils.helpers import paginate, parse_date, utcnow
from app.utils.permissions import Role
from app.utils.web import run

bp = Blueprint("reports", __name__, url_prefix="/reports")


def _staff_only():
    if current_user.role not in Role.STAFF:
        abort(403)


@bp.route("/", methods=["GET", "POST"])
@login_required
def index():
    _staff_only()
    if not current_user.can("report.view"):
        abort(403)
    apmcs = Apmc.query.filter_by(active=True).order_by(Apmc.name).all()
    if request.method == "POST":
        code = request.form.get("code")
        d_from = parse_date(request.form.get("date_from")) or date.today()
        d_to = parse_date(request.form.get("date_to")) or d_from
        apmc_id = request.form.get("apmc_id", type=int) or current_user.apmc_id
        params = {k: (request.form.get(f"param_{k}") or "").strip() for k in ("seal", "shipment", "order", "farmer")}
        rec, resp, _ = run(lambda: report_service.generate(code, apmc_id, d_from, d_to, current_user, params),
                           redirect_to=lambda r: url_for("reports.view", report_id=r.id))
        if rec is not None:
            flash(f"Report {rec.report_no} generated ({rec.row_count} rows).", "success")
        return resp
    q = report_service.visible_query(current_user)
    if request.args.get("code"):
        q = q.filter(ReportRecord.code == request.args["code"])
    if request.args.get("status"):
        q = q.filter(ReportRecord.status == request.args["status"])
    page = paginate(q, search_fields=[ReportRecord.report_no, ReportRecord.title],
                    sort_fields={"created": ReportRecord.created_at, "code": ReportRecord.code},
                    default_sort=ReportRecord.id.desc())
    grouped = {g: [r for r in REPORTS.values() if r.group == g] for g in GROUPS}
    today = date.today()
    return render_template("reports/index.html", page=page, grouped=grouped, reports=REPORTS, apmcs=apmcs,
                           statuses=STATUS_CODES, today=today, month_start=today.replace(day=1),
                           preselect=request.args.get("generate"))


@bp.get("/<int:report_id>")
@login_required
def view(report_id):
    rec = report_service.get(report_id)
    if not report_service.visible_query(current_user).filter(ReportRecord.id == rec.id).first():
        abort(403)
    versions = ReportRecord.query.filter_by(code=rec.code, apmc_id=rec.apmc_id, period_from=rec.period_from,
                                            period_to=rec.period_to).order_by(ReportRecord.version.desc()).all()
    actions = [s for s in report_service.FLOW.get(rec.status, []) if report_service.can_transition(rec, current_user, s)]
    return render_template("reports/view.html", rec=rec, snap=rec.snapshot, versions=versions, actions=actions,
                           formats=EXPORT_FORMATS, verify_url=report_service.verify_url(rec),
                           intact=report_service.checksum_of(rec.snapshot) == rec.data_checksum)


@bp.post("/<int:report_id>/status")
@login_required
def status(report_id):
    rec = report_service.get(report_id)
    new = request.form.get("status")
    _, resp, _ = run(lambda: report_service.transition(rec, new, current_user, request.form.get("remarks")),
                     f"Report moved to {new}.", url_for("reports.view", report_id=rec.id))
    return resp


@bp.get("/<int:report_id>/export/<fmt>")
@login_required
def export(report_id, fmt):
    rec = report_service.get(report_id)
    if not report_service.visible_query(current_user).filter(ReportRecord.id == rec.id).first():
        abort(403)
    if fmt not in EXPORT_FORMATS:
        abort(404)
    data, mime, name = report_service.export(rec, fmt, current_user)
    db.session.commit()
    disp = "inline" if fmt in ("html",) or request.args.get("inline") else "attachment"
    return Response(data, mimetype=mime, headers={"Content-Disposition": f'{disp}; filename="{name}"'})


@bp.get("/verify/<checksum>")
def verify(checksum):
    """Public: authenticity of a report (from the QR on printed/exported reports). No data rows are shown."""
    rec, result = report_service.verify(checksum)
    return render_template("reports/verify.html", rec=rec, result=result, checksum=checksum)


@bp.route("/my-statements", methods=["GET", "POST"])
@login_required
def my_statements():
    if current_user.role != Role.FARMER:
        abort(403)
    farmer = current_user.party
    if farmer is None:
        return redirect(url_for("auth.onboarding"))
    orders = SaleOrder.query.filter(SaleOrder.farmer_id == farmer.id, SaleOrder.status != "CANCELLED") \
        .order_by(SaleOrder.id.desc()).all()
    if request.method == "POST":
        order_no = request.form.get("order")
        fmt = request.form.get("fmt", "pdf")
        if order_no and not any(o.order_no == order_no for o in orders):
            abort(403)
        params = {"order": order_no} if order_no else {"farmer": farmer.farmer_code}
        d_from = parse_date(request.form.get("date_from")) or date.today().replace(month=1, day=1)
        d_to = parse_date(request.form.get("date_to")) or date.today()
        rec, resp, _ = run(lambda: report_service.generate("FPS", farmer.apmc_id, d_from, d_to, current_user, params))
        if rec is None:
            return resp
        data, mime, name = report_service.export(rec, fmt if fmt in ("pdf", "csv", "xlsx") else "pdf", current_user)
        db.session.commit()
        return Response(data, mimetype=mime, headers={"Content-Disposition": f'attachment; filename="{name}"'})
    history = ReportRecord.query.filter_by(code="FPS", generated_by_id=current_user.id) \
        .order_by(ReportRecord.id.desc()).limit(20).all()
    return render_template("reports/my_statements.html", orders=orders, farmer=farmer, history=history,
                           year_start=date.today().replace(month=1, day=1), today=date.today())


@bp.get("/analytics")
@login_required
def analytics():
    _staff_only()
    days = request.args.get("days", 90, type=int)
    days = max(7, min(days, 366))
    since = utcnow() - timedelta(days=days)
    apmc_id = current_user.apmc_id if current_user.role not in ("admin", "auditor") else request.args.get("apmc", type=int)
    oq = SaleOrder.query.filter(SaleOrder.created_at >= since, SaleOrder.status != "CANCELLED")
    lq = ProduceLot.query.filter(ProduceLot.created_at >= since)
    if apmc_id:
        oq = oq.filter(SaleOrder.apmc_id == apmc_id)
        lq = lq.filter(ProduceLot.apmc_id == apmc_id)
    orders, lots = oq.all(), lq.all()
    names = {c.id: c.name for c in Commodity.query.all()}
    price = defaultdict(dict)  # commodity -> date -> [prices]
    gtv = Counter()
    for o in orders:
        d = o.created_at.date().isoformat()
        price[names[o.commodity_id]].setdefault(d, []).append(float(o.unit_price))
        gtv[d] += float(o.gross_amount)
    dates = sorted({d for p in price.values() for d in p} | set(gtv))
    price_series = {c: [round(sum(p[d]) / len(p[d]), 2) if d in p else None for d in dates] for c, p in price.items()}
    arrivals = defaultdict(Counter)
    for lot in lots:
        arrivals[names[lot.commodity_id]][lot.created_at.date().isoformat()] += float(lot.quantity or 0)
    arr_dates = sorted({d for a in arrivals.values() for d in a})
    arrival_series = {c: [round(a.get(d, 0), 2) for d in arr_dates] for c, a in arrivals.items()}
    buckets = Counter()
    for o in orders:
        st = [s for s in o.settlements if s.beneficiary_type == "FARMER" and s.paid_at]
        if st:
            h = (st[0].paid_at - o.created_at).total_seconds() / 3600
            buckets["<24h" if h < 24 else "24-48h" if h < 48 else "48-72h" if h < 72 else ">72h"] += 1
    buyers = Counter()
    for o in orders:
        buyers[o.buyer.business_name] += float(o.gross_amount)
    sq = Shipment.query.filter(Shipment.delivered_at.isnot(None), Shipment.created_at >= since).all()
    transport = defaultdict(lambda: [0, 0])
    for s in sq:
        transport[s.transporter.name][0] += 1
        if s.expected_delivery_at and s.delivered_at <= s.expected_delivery_at + timedelta(hours=1):
            transport[s.transporter.name][1] += 1
    fraud = Counter(a.anomaly_type.replace("_", " ").title()
                    for a in FraudAlert.query.filter(FraudAlert.created_at >= since))
    data = {
        "dates": dates, "price": price_series, "gtv": [round(gtv.get(d, 0), 2) for d in dates],
        "arr_dates": arr_dates, "arrivals": arrival_series,
        "settle": {k: buckets.get(k, 0) for k in ("<24h", "24-48h", "48-72h", ">72h")},
        "buyers": buyers.most_common(8),
        "transport": {k: round(100 * v[1] / v[0], 1) for k, v in transport.items() if v[0]},
        "fraud": dict(fraud),
    }
    kpi = {"orders": len(orders), "gtv": sum(gtv.values()), "lots": len(lots),
           "qty": sum(float(lot.quantity or 0) for lot in lots), "buyers": len(buyers)}
    return render_template("reports/analytics.html", data=data, kpi=kpi, days=days,
                           apmcs=Apmc.query.all() if current_user.role in ("admin", "auditor") else [])

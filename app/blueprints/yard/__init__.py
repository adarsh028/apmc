"""Yard Trade (UI) - gate inward, yard lots, inventory and stock corrections."""
import re
import uuid

from flask import Blueprint, abort, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload, selectinload

from app.extensions import db
from app.models import Apmc, Commodity, Farmer, Gate, Grade, MarketYard, Variety
from app.models.yard import CommissionAgent, InwardGatePass, InwardStatus, YardLocation, YardLot
from app.models.yard_ledger import InventoryBalance, InventoryTransaction, StockAdjustment
from app.services.errors import ValidationError
from app.services.yard import access, adjustments, gate, inventory, lots
from app.utils.helpers import paginate, utcnow
from app.utils.web import form_data, run

bp = Blueprint("yard", __name__, url_prefix="/yard")

ROW_RE = re.compile(r"^(?P<prefix>[a-z]+)_(?P<idx>\d+)_(?P<field>\w+)$")


def _need(*perms):
    if not any(current_user.can(p) for p in perms):
        abort(403)


def _apmc_id():
    """Staff work in their own APMC; the (APMC-less) system admin defaults to the first one."""
    if current_user.apmc_id:
        return current_user.apmc_id
    first = Apmc.query.order_by(Apmc.id).first()
    return first.id if first else None


def parse_rows(prefix):
    """Repeating form rows `<prefix>_<n>_<field>` -> (rows, form_indexes). Completely empty rows are dropped."""
    rows = {}
    for key in request.form:
        m = ROW_RE.match(key)
        if m and m["prefix"] == prefix:
            rows.setdefault(int(m["idx"]), {})[m["field"]] = (request.form.get(key) or "").strip()
    idxs = [i for i in sorted(rows) if any(v for v in rows[i].values())]
    return [rows[i] for i in idxs], idxs


def remap_errors(details, prefix, idxs):
    """The service numbers rows by position; the form by their original index - translate back."""
    out = {}
    for k, v in (details or {}).items():
        m = re.match(rf"^{prefix}_(\d+)_(\w+)$", k)
        if m and int(m[1]) < len(idxs):
            out[f"{prefix}_{idxs[int(m[1])]}_{m[2]}"] = v
        else:
            out[k] = v
    return out


# ------------------------------------------------------------------ home
@bp.get("/")
@login_required
def index():
    _need("yard.view")
    balances = access.scope_lots(InventoryBalance.query.join(YardLot, YardLot.id == InventoryBalance.lot_id))
    totals = inventory.totals(balances)
    passes = access.scope_passes(InwardGatePass.query)
    today = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    stats = {
        "passes_today": passes.filter(InwardGatePass.arrived_at >= today).count(),
        "awaiting": passes.filter(InwardGatePass.status.in_([InwardStatus.REGISTERED, InwardStatus.ALLOCATED])).count(),
        "lots": access.scope_lots(YardLot.query).filter(YardLot.status == "AVAILABLE").count(),
        "pending_adjustments": (StockAdjustment.query.join(YardLot).filter(StockAdjustment.status == "PENDING").count()
                                if current_user.can("yard.stock_approve") else 0),
    }
    recent = (passes.options(selectinload(InwardGatePass.items)).order_by(InwardGatePass.arrived_at.desc())
              .limit(8).all())
    return render_template("yard/index.html", totals=totals, stats=stats, recent=recent,
                           visible=lambda p: access.visible_items(p))


# ------------------------------------------------------------------ gate inward
@bp.get("/inward")
@login_required
def inward_list():
    _need("yard.view")
    q = access.scope_passes(InwardGatePass.query).options(selectinload(InwardGatePass.items))
    counts = dict(access.scope_passes(db.session.query(InwardGatePass.status, db.func.count(InwardGatePass.id)))
                  .group_by(InwardGatePass.status).all())
    if request.args.get("status"):
        q = q.filter(InwardGatePass.status == request.args["status"])
    page = paginate(q, [InwardGatePass.pass_no, InwardGatePass.vehicle_reg_no, InwardGatePass.driver_name],
                    {"pass": InwardGatePass.pass_no, "arrived": InwardGatePass.arrived_at,
                     "vehicle": InwardGatePass.vehicle_reg_no, "status": InwardGatePass.status},
                    InwardGatePass.arrived_at.desc())
    return render_template("yard/inward_list.html", page=page, counts=counts, visible=access.visible_items)


def _form_ctx(apmc_id):
    farmers = Farmer.query.filter_by(apmc_id=apmc_id, status="APPROVED").order_by(Farmer.full_name).all()
    commodities = Commodity.query.filter_by(active=True).order_by(Commodity.name).all()
    ag = [a for a in CommissionAgent.query.filter_by(apmc_id=apmc_id).order_by(CommissionAgent.business_name)
          if a.eligible]
    varieties = {c.id: [{"id": v.id, "name": v.name} for v in c.varieties.filter_by(active=True)] for c in commodities}
    agent_locations = {a.id: [{"id": loc.id, "label": loc.label} for loc in a.authorized_locations()] for a in ag}
    gates = (Gate.query.join(MarketYard, MarketYard.id == Gate.yard_id)
             .filter(MarketYard.apmc_id == apmc_id, Gate.gate_type.in_(["IN", "BOTH"]), Gate.active.is_(True)).all())
    return dict(farmers=farmers, commodities=commodities, agents=ag, varieties=varieties,
                agent_locations=agent_locations, gates=gates, now=utcnow())


@bp.route("/inward/new", methods=["GET", "POST"])
@login_required
def inward_new():
    _need("yard.inward")
    apmc_id = _apmc_id()
    data, errors, rows, idxs = {}, {}, [{}], [0]
    if request.method == "POST":
        data = form_data(datetimes=("arrived_at",), ints=("gate_id",))
        rows, idxs = parse_rows("item")
        gp, resp, err = run(
            lambda: gate.register_inward(current_user, data, rows, idem_key=request.form.get("idem_key"),
                                         apmc_id=apmc_id),
            lambda r: f"Gate pass {r.pass_no} registered.", lambda r: url_for("yard.inward_detail", pass_no=r.pass_no))
        if err is None:
            return resp
        errors = remap_errors(err.details, "item", idxs)
        rows = rows or [{}]
        if not idxs:
            idxs = [0]
        return render_template("yard/inward_form.html", data=data, errors=errors, rows=list(zip(idxs, rows, strict=True)),
                               idem_key=request.form.get("idem_key") or uuid.uuid4().hex, **_form_ctx(apmc_id)), 422
    return render_template("yard/inward_form.html", data=data, errors=errors, rows=[(0, {})],
                           idem_key=uuid.uuid4().hex, **_form_ctx(apmc_id))


def _pass_or_404(pass_no):
    gp = InwardGatePass.query.filter_by(pass_no=pass_no).first_or_404()
    access.assert_pass_access(gp)
    return gp


@bp.get("/inward/<pass_no>")
@login_required
def inward_detail(pass_no):
    _need("yard.view")
    gp = _pass_or_404(pass_no)
    items = access.visible_items(gp)
    ctx = {}
    if current_user.can("yard.inward") and gp.status in (InwardStatus.REGISTERED, InwardStatus.ALLOCATED):
        ctx = _form_ctx(gp.apmc_id)
    lots_by_item = {i.id: list(i.lots) for i in items}
    return render_template("yard/inward_detail.html", gp=gp, items=items, lots_by_item=lots_by_item,
                           partial=len(items) != len(gp.items), idem_key=uuid.uuid4().hex, **ctx)


@bp.post("/inward/<pass_no>/allocate/<int:item_id>")
@login_required
def inward_allocate(pass_no, item_id):
    _need("yard.inward")
    gp = _pass_or_404(pass_no)
    item = next((i for i in gp.items if i.id == item_id), None) or abort(404)
    d = form_data(ints=("agent_id", "location_id"))
    return run(lambda: gate.allocate_item(current_user, item, d.get("agent_id"), d.get("location_id")),
               "Allocation updated.", url_for("yard.inward_detail", pass_no=pass_no),
               url_for("yard.inward_detail", pass_no=pass_no))[1]


@bp.post("/inward/<pass_no>/receive")
@login_required
def inward_receive(pass_no):
    _need("yard.inward")
    gp = _pass_or_404(pass_no)
    locs = {k[4:]: v for k, v in request.form.items() if k.startswith("loc_") and v}
    return run(lambda: gate.receive(current_user, gp, locs, idem_key=request.form.get("idem_key")),
               lambda r: f"{r.pass_no} received at the yard - lots created and stock credited.",
               url_for("yard.inward_detail", pass_no=pass_no), url_for("yard.inward_detail", pass_no=pass_no))[1]


@bp.post("/inward/<pass_no>/cancel")
@login_required
def inward_cancel(pass_no):
    _need("yard.inward")
    gp = _pass_or_404(pass_no)
    return run(lambda: gate.cancel(current_user, gp, request.form.get("reason")), "Gate pass cancelled.",
               url_for("yard.inward_detail", pass_no=pass_no), url_for("yard.inward_detail", pass_no=pass_no))[1]


# ------------------------------------------------------------------ lots
def _lot_query():
    return (access.scope_lots(YardLot.query.join(Farmer, Farmer.id == YardLot.farmer_id))
            .options(joinedload(YardLot.farmer), joinedload(YardLot.commodity), joinedload(YardLot.agent),
                     joinedload(YardLot.location), joinedload(YardLot.variety), selectinload(YardLot.balance)))


def _filters(q):
    a = request.args
    if a.get("commodity", type=int):
        q = q.filter(YardLot.commodity_id == a.get("commodity", type=int))
    if a.get("agent", type=int):
        q = q.filter(YardLot.agent_id == a.get("agent", type=int))
    if a.get("location", type=int):
        q = q.filter(YardLot.location_id == a.get("location", type=int))
    if a.get("farmer", type=int):
        q = q.filter(YardLot.farmer_id == a.get("farmer", type=int))
    if a.get("status"):
        q = q.filter(YardLot.status == a["status"])
    return q


def _pick_lists():
    apmc_id = _apmc_id()
    return dict(
        commodities=Commodity.query.filter_by(active=True).order_by(Commodity.name).all(),
        agents=(CommissionAgent.query.filter_by(apmc_id=apmc_id).order_by(CommissionAgent.business_name).all()
                if access.current_agent() is None else []),
        locations=(YardLocation.query.join(YardLocation.yard).filter_by(apmc_id=apmc_id)
                   .order_by(YardLocation.code).all()),
        farmers=(Farmer.query.filter_by(apmc_id=apmc_id, status="APPROVED").order_by(Farmer.full_name).all()
                 if current_user.role != "farmer" else []))


@bp.get("/lots")
@login_required
def lots_list():
    _need("yard.view")
    q = _filters(_lot_query())
    page = paginate(q, [YardLot.lot_no, Farmer.full_name, Farmer.farmer_code],
                    {"lot": YardLot.lot_no, "created": YardLot.created_at, "status": YardLot.status,
                     "qty": YardLot.estimated_qty}, YardLot.created_at.desc())
    return render_template("yard/lots.html", page=page, **_pick_lists())


def _lot_or_404(lot_no):
    lot = YardLot.query.filter_by(lot_no=lot_no).first_or_404()
    access.assert_lot_access(lot)
    return lot


@bp.get("/lots/<lot_no>")
@login_required
def lot_detail(lot_no):
    _need("yard.view")
    lot = _lot_or_404(lot_no)
    ledger = (InventoryTransaction.query.filter_by(lot_id=lot.id).order_by(InventoryTransaction.id.desc())
              .limit(100).all())
    ctx = dict(
        locations=YardLocation.query.join(YardLocation.yard).filter_by(apmc_id=lot.apmc_id).filter(
            YardLocation.active.is_(True)).order_by(YardLocation.code).all(),
        agents=[a for a in CommissionAgent.query.filter_by(apmc_id=lot.apmc_id) if a.eligible],
        varieties=Variety.query.filter_by(commodity_id=lot.commodity_id, active=True).all(),
        grades=Grade.query.filter_by(commodity_id=lot.commodity_id).order_by(Grade.rank).all())
    return render_template("yard/lot_detail.html", lot=lot, bal=lot.balance, ledger=ledger, idem_key=uuid.uuid4().hex,
                           custody=lot.custody.all(), children=lot.children,
                           can_agent_change=current_user.can("agent.manage"),
                           adjustments=StockAdjustment.query.filter_by(lot_id=lot.id).order_by(
                               StockAdjustment.id.desc()).all(), **ctx)


def _back(lot_no):
    return url_for("yard.lot_detail", lot_no=lot_no)


@bp.post("/lots/<lot_no>/split")
@login_required
def lot_split(lot_no):
    lot = _lot_or_404(lot_no)
    parts, _ = parse_rows("part")
    return run(lambda: lots.split_lot(current_user, lot, parts, request.form.get("reason"),
                                      idem_key=request.form.get("idem_key")),
               lambda r: f"Split into {', '.join(c.lot_no for c in r)}.", _back(lot_no), _back(lot_no))[1]


@bp.post("/lots/<lot_no>/transfer")
@login_required
def lot_transfer(lot_no):
    lot = _lot_or_404(lot_no)
    d = form_data(ints=("agent_id", "location_id"))
    return run(lambda: lots.transfer(current_user, lot, d.get("agent_id"), d.get("location_id"), d.get("reason"),
                                     idem_key=request.form.get("idem_key")),
               "Custody / location updated.", _back(lot_no), _back(lot_no))[1]


@bp.post("/lots/<lot_no>/verify")
@login_required
def lot_verify(lot_no):
    lot = _lot_or_404(lot_no)
    return run(lambda: lots.record_verified_quantity(current_user, lot, request.form.get("verified_qty"),
                                                     request.form.get("reason") or "Inward verification weighment",
                                                     idem_key=request.form.get("idem_key")),
               "Verified quantity recorded.", _back(lot_no), _back(lot_no))[1]


@bp.post("/lots/<lot_no>/quality")
@login_required
def lot_quality(lot_no):
    lot = _lot_or_404(lot_no)
    d = form_data(ints=("variety_id", "grade_id"))
    return run(lambda: lots.update_quality(current_user, lot, d.get("variety_id"), d.get("grade_id")),
               "Variety / grade updated.", _back(lot_no), _back(lot_no))[1]


# ------------------------------------------------------------------ inventory
@bp.get("/inventory")
@login_required
def inventory_view():
    _need("yard.view")
    q = _filters(access.scope_lots(InventoryBalance.query.join(YardLot, YardLot.id == InventoryBalance.lot_id)
                                   .join(Farmer, Farmer.id == YardLot.farmer_id)))
    totals = inventory.totals(q)
    page = paginate(q.options(joinedload(InventoryBalance.lot).joinedload(YardLot.farmer),
                              joinedload(InventoryBalance.lot).joinedload(YardLot.commodity),
                              joinedload(InventoryBalance.lot).joinedload(YardLot.agent),
                              joinedload(InventoryBalance.lot).joinedload(YardLot.location)),
                    [YardLot.lot_no, Farmer.full_name], {"lot": YardLot.lot_no, "unsold": InventoryBalance.unsold,
                                                         "physical": InventoryBalance.unsold}, YardLot.lot_no)
    discrepancies = sum(1 for b in page.items if b.discrepancy != 0)
    return render_template("yard/inventory.html", page=page, totals=totals, discrepancies=discrepancies,
                           **_pick_lists())


# ------------------------------------------------------------------ stock corrections
@bp.get("/adjustments")
@login_required
def adjustments_list():
    _need("yard.stock_adjust", "yard.stock_approve")
    q = (access.scope_lots(StockAdjustment.query.join(YardLot, YardLot.id == StockAdjustment.lot_id))
         .options(joinedload(StockAdjustment.lot), joinedload(StockAdjustment.requested_by)))
    if request.args.get("status"):
        q = q.filter(StockAdjustment.status == request.args["status"])
    page = paginate(q, [StockAdjustment.adj_no, YardLot.lot_no], {"created": StockAdjustment.created_at},
                    StockAdjustment.created_at.desc())
    lots_ = (access.scope_lots(YardLot.query).filter(YardLot.status == "AVAILABLE").order_by(YardLot.lot_no).all()
             if current_user.can("yard.stock_adjust") else [])
    return render_template("yard/adjustments.html", page=page, lots=lots_, reasons=list(adjustments.REASON_CODES),
                           errors={}, data={})


@bp.post("/adjustments/new")
@login_required
def adjustment_new():
    _need("yard.stock_adjust")
    d = form_data(decimals=("delta_qty",))
    lot = YardLot.query.filter_by(lot_no=d.get("lot_no")).first()
    if lot is None:
        return run(lambda: (_ for _ in ()).throw(ValidationError("Select a lot", details={"lot_no": "required"})),
                   None, None, url_for("yard.adjustments_list"))[1]
    return run(lambda: adjustments.request_adjustment(current_user, lot, d.get("delta_qty"), d.get("reason_code"),
                                                      d.get("reason")),
               lambda r: f"Correction {r.adj_no} submitted for approval.", url_for("yard.adjustments_list"),
               url_for("yard.adjustments_list"))[1]


@bp.post("/adjustments/<int:adj_id>/decide")
@login_required
def adjustment_decide(adj_id):
    _need("yard.stock_approve")
    adj = db.session.get(StockAdjustment, adj_id) or abort(404)
    approve = request.form.get("decision") == "approve"
    return run(lambda: adjustments.decide(current_user, adj, approve, request.form.get("note") or request.form.get("reason")),
               lambda r: f"{r.adj_no} {r.status.lower()}.", url_for("yard.adjustments_list"),
               url_for("yard.adjustments_list"))[1]

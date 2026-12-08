"""Commission agents and yard locations (UI)."""
from flask import Blueprint, abort, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Apmc, MarketYard
from app.models.yard import AgentLocation, AgentStatus, CommissionAgent, YardLocation, YardLot
from app.services.yard import access, agents
from app.utils.helpers import paginate
from app.utils.web import form_data, run

bp = Blueprint("agents", __name__, url_prefix="/agents")

AGENT_DATES = ("licence_valid_from", "licence_valid_to")


def _need():
    if not current_user.can("agent.manage"):
        abort(403)


def _apmc_id():
    if current_user.apmc_id:
        return current_user.apmc_id
    first = Apmc.query.order_by(Apmc.id).first()
    return first.id if first else None


def _scoped(q):
    return q if current_user.role == "admin" or not current_user.apmc_id else q.filter(
        CommissionAgent.apmc_id == current_user.apmc_id)


def _agent_or_404(agent_id):
    a = db.session.get(CommissionAgent, agent_id) or abort(404)
    access.assert_apmc(a.apmc_id)
    return a


@bp.get("/")
@login_required
def index():
    _need()
    q = _scoped(CommissionAgent.query)
    if request.args.get("status"):
        q = q.filter(CommissionAgent.status == request.args["status"])
    page = paginate(q, [CommissionAgent.business_name, CommissionAgent.agent_code, CommissionAgent.licence_no,
                        CommissionAgent.contact_name],
                    {"name": CommissionAgent.business_name, "status": CommissionAgent.status,
                     "licence": CommissionAgent.licence_valid_to}, CommissionAgent.business_name)
    return render_template("agents/index.html", page=page, statuses=AgentStatus.ALL)


@bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    _need()
    if request.method == "POST":
        data = form_data(dates=AGENT_DATES)
        res, resp, err = run(lambda: agents.create_agent(current_user, data, _apmc_id()),
                             lambda r: f"Agent {r[0].agent_code} registered"
                                       + (f". Temporary password for {r[0].user.username}: {r[1]}" if r[1] else "."),
                             lambda r: url_for("agents.detail", agent_id=r[0].id))
        if err is None:
            return resp
        return render_template("agents/form.html", data=data, errors=err.details, agent=None), 422
    return render_template("agents/form.html", data={}, errors={}, agent=None)


@bp.route("/<int:agent_id>/edit", methods=["GET", "POST"])
@login_required
def edit(agent_id):
    _need()
    a = _agent_or_404(agent_id)
    if request.method == "POST":
        data = form_data(dates=AGENT_DATES)
        _, resp, err = run(lambda: agents.update_agent(current_user, a, data), "Agent updated.",
                           url_for("agents.detail", agent_id=a.id))
        if err is None:
            return resp
        return render_template("agents/form.html", data=data, errors=err.details, agent=a), 422
    return render_template("agents/form.html", data=agents.agent_to_dict(a), errors={}, agent=a)


@bp.get("/<int:agent_id>")
@login_required
def detail(agent_id):
    _need()
    a = _agent_or_404(agent_id)
    bals = (db.session.query(db.func.coalesce(db.func.sum(YardLot.estimated_qty), 0))
            .filter(YardLot.agent_id == a.id, YardLot.status == "AVAILABLE").scalar())
    lots = YardLot.query.filter_by(agent_id=a.id, status="AVAILABLE").order_by(YardLot.lot_no).limit(50).all()
    all_locs = (YardLocation.query.join(MarketYard, MarketYard.id == YardLocation.yard_id)
                .filter(MarketYard.apmc_id == a.apmc_id, YardLocation.active.is_(True)).order_by(YardLocation.code).all())
    from datetime import date
    return render_template("agents/detail.html", a=a, lots=lots, stock=bals, all_locs=all_locs, today=date.today(),
                           assignments=a.locations.order_by(AgentLocation.valid_from.desc()).all())


@bp.post("/<int:agent_id>/status")
@login_required
def set_status(agent_id):
    _need()
    a = _agent_or_404(agent_id)
    return run(lambda: agents.set_status(current_user, a, request.form.get("status"), request.form.get("reason")),
               lambda r: f"Agent is now {r.status.title()}.", url_for("agents.detail", agent_id=a.id),
               url_for("agents.detail", agent_id=a.id))[1]


@bp.post("/<int:agent_id>/locations")
@login_required
def authorize(agent_id):
    _need()
    a = _agent_or_404(agent_id)
    d = form_data(dates=("valid_from", "valid_to"), ints=("location_id",))
    loc = db.session.get(YardLocation, d.get("location_id") or 0) or abort(404)
    return run(lambda: agents.authorize_location(current_user, a, loc, d.get("valid_from"), d.get("valid_to")),
               "Location authorised.", url_for("agents.detail", agent_id=a.id), url_for("agents.detail", agent_id=a.id))[1]


@bp.post("/<int:agent_id>/locations/<int:al_id>/revoke")
@login_required
def revoke(agent_id, al_id):
    _need()
    a = _agent_or_404(agent_id)
    al = db.session.get(AgentLocation, al_id)
    if al is None or al.agent_id != a.id:
        abort(404)
    return run(lambda: agents.revoke_location(current_user, al), "Authorisation revoked.",
               url_for("agents.detail", agent_id=a.id), url_for("agents.detail", agent_id=a.id))[1]


# ------------------------------------------------------------------ yard locations
@bp.route("/locations", methods=["GET", "POST"])
@login_required
def locations():
    _need()
    apmc_id = _apmc_id()
    yards = MarketYard.query.filter_by(apmc_id=apmc_id).order_by(MarketYard.code).all()
    data, errors = {}, {}
    if request.method == "POST":
        data = form_data(ints=("yard_id",), decimals=("capacity_qty",))
        _, resp, err = run(lambda: agents.create_location(current_user, data, apmc_id), "Yard location added.",
                           url_for("agents.locations"))
        if err is None:
            return resp
        errors = err.details
    q = (YardLocation.query.join(MarketYard, MarketYard.id == YardLocation.yard_id)
         .filter(MarketYard.apmc_id == apmc_id))
    page = paginate(q, [YardLocation.code, YardLocation.name], {"code": YardLocation.code}, YardLocation.code)
    stock = {loc.id: agents.physical_stock_at(loc) for loc in page.items}
    return render_template("agents/locations.html", page=page, yards=yards, types=agents.LOCATION_TYPES, data=data,
                           errors=errors, stock=stock), (422 if errors else 200)


@bp.post("/locations/<int:loc_id>/toggle")
@login_required
def toggle_location(loc_id):
    _need()
    loc = db.session.get(YardLocation, loc_id) or abort(404)
    return run(lambda: agents.toggle_location(current_user, loc), "Location updated.",
               url_for("agents.locations"), url_for("agents.locations"))[1]

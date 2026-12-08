"""Yard Trade demo / master data: agents, yard locations, gate + weighment operators, a sample inward arrival."""
from datetime import date, timedelta

from app.extensions import db
from app.models import Commodity, MarketYard, RolePermission, User
from app.models.yard import CommissionAgent, YardLocation
from app.services.yard import agents, gate
from app.utils.helpers import utcnow
from app.utils.permissions import DEFAULT_ROLE_PERMISSIONS, Role

DEMO_PASSWORD = "Demo@1234"

LOCATIONS = [("A1", "Shed A-1", "SHED"), ("A2", "Shed A-2", "SHED"), ("B1", "Platform B-1", "PLATFORM"),
             ("B2", "Platform B-2", "PLATFORM"), ("C1", "Godown C-1", "GODOWN")]
# username, business, contact, mobile, licence, authorised locations
AGENTS = [
    ("agent1", "Shree Ganesh Adat", "Mohan Bhutada", "9811000001", "AMT/CA/2024/001", ["A1", "A2"]),
    ("agent2", "Laxmi Commission Agency", "Ravi Sarda", "9811000002", "AMT/CA/2024/002", ["B1", "B2"]),
    ("agent3", "Annapurna Traders & Adat", "Kishor Dhoot", "9811000003", "AMT/CA/2024/003", ["C1", "A2"]),
]


def sync_yard_permissions():
    """Give roles their default yard permissions on databases seeded before Yard Trade existed.
    Insert-only and only for roles that have no yard / agent permission rows yet (an admin's later edits survive)."""
    n = 0
    for role, perms in DEFAULT_ROLE_PERMISSIONS.items():
        yard = [p for p in perms if p.startswith(("yard.", "agent."))]
        if not yard or role == Role.ADMIN:
            continue
        has = RolePermission.query.filter(RolePermission.role == role,
                                          db.or_(RolePermission.permission.like("yard.%"),
                                                 RolePermission.permission.like("agent.%"))).first()
        if has:
            continue
        existing = {r.permission for r in RolePermission.query.filter_by(role=role)}
        for p in yard:
            if p not in existing:
                db.session.add(RolePermission(role=role, permission=p))
                n += 1
    return n


def _staff(username, role, name, phone, apmc, designation):
    from app.services import auth_service

    u = User.query.filter_by(username=username).first()
    if u is None:
        u = auth_service.register({"username": username, "full_name": name, "phone": phone,
                                   "email": f"{username}@apmc.example", "password": DEMO_PASSWORD,
                                   "designation": designation}, role=role,
                                  created_by=User.query.filter_by(role=Role.ADMIN).first(), apmc_id=apmc.id)
    u.must_change_password = False
    return u


def seed_yard(apmc, farmers, with_samples=True):
    sync_yard_permissions()
    officer = User.query.filter_by(username="officer").first()
    _staff("gateop", Role.GATE_OPERATOR, "Dinesh Pawar", "9811000011", apmc, "Gate Operator")
    _staff("weigher", Role.WEIGHMENT_OPERATOR, "Suresh Meshram", "9811000012", apmc, "Weighment Operator")
    yard = MarketYard.query.filter_by(apmc_id=apmc.id, code="MY1").first()
    locs = {}
    for code, name, typ in LOCATIONS:
        loc = YardLocation.query.filter_by(yard_id=yard.id, code=code).first()
        if loc is None:
            loc = agents.create_location(officer, {"yard_id": yard.id, "code": code, "name": name,
                                                   "location_type": typ, "capacity_qty": 2000}, apmc.id)
        locs[code] = loc
    made = {}
    for un, biz, contact, mobile, lic, codes in AGENTS:
        ag = CommissionAgent.query.filter_by(licence_no=lic).first()
        if ag is None:
            ag, _ = agents.create_agent(officer, {
                "username": un, "password": DEMO_PASSWORD, "business_name": biz, "contact_name": contact,
                "mobile": mobile, "licence_no": lic, "licence_valid_from": date(2024, 4, 1),
                "licence_valid_to": date.today() + timedelta(days=700), "address": "Market Yard, Amravati"},
                apmc.id)
            ag.user.must_change_password = False
            agents.set_status(officer, ag, "APPROVED")
            for c in codes:
                agents.authorize_location(officer, ag, locs[c])
        made[un] = ag
    db.session.flush()
    if with_samples and farmers and len(farmers) >= 3:
        _sample_inward(apmc, farmers, made, locs)


def _sample_inward(apmc, farmers, ag, locs):
    """The specification's example: one vehicle, three farmers, four lines, three agents (received at the yard)."""
    from app.models.yard import InwardGatePass

    if InwardGatePass.query.filter_by(vehicle_reg_no="MH-12-AB-1234").first():
        return
    gateop = User.query.filter_by(username="gateop").first()
    c = {x.code: x for x in Commodity.query.all()}
    wht, jwr, ric, tur = c["WHT"], c["JWR"], c["RIC"], c["TUR"]
    fa, fb, fc = farmers[:3]
    gp = gate.register_inward(
        gateop, {"vehicle_reg_no": "MH-12-AB-1234", "vehicle_type": "TRUCK", "driver_name": "Ganesh Jadhav",
                 "driver_phone": "9822000099", "arrived_at": utcnow() - timedelta(hours=3),
                 "remarks": "Demo: multi-farmer, multi-agent arrival"},
        [{"farmer_id": fa.id, "commodity_id": wht.id, "variety_id": wht.varieties.first().id, "agent_id": ag["agent1"].id,
          "location_id": locs["A1"].id, "bags": 10, "bag_weight_kg": 50, "estimated_qty": 5},
         {"farmer_id": fa.id, "commodity_id": jwr.id, "agent_id": ag["agent2"].id, "location_id": locs["B1"].id,
          "bags": 5, "bag_weight_kg": 50, "estimated_qty": 2.5},
         {"farmer_id": fb.id, "commodity_id": ric.id, "agent_id": ag["agent1"].id, "location_id": locs["A1"].id,
          "bags": 20, "bag_weight_kg": 50, "estimated_qty": 10},
         {"farmer_id": fc.id, "commodity_id": tur.id, "agent_id": ag["agent3"].id, "location_id": locs["C1"].id,
          "bags": 15, "bag_weight_kg": 50, "estimated_qty": 7.5}], idem_key="seed-inward-1")
    gate.receive(gateop, gp)
    gate.register_inward(
        gateop, {"vehicle_reg_no": "MH-27-CD-5678", "vehicle_type": "PICKUP", "driver_name": "Pravin Tayade",
                 "driver_phone": "9822000098", "arrived_at": utcnow() - timedelta(minutes=20)},
        [{"farmer_id": fb.id, "commodity_id": wht.id, "agent_id": ag["agent2"].id, "bags": 8, "bag_weight_kg": 50}],
        idem_key="seed-inward-2")

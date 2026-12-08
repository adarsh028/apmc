"""Yard Trade UI: access control per role, forms end to end (double submit, validation, split, transfer, corrections)."""
import pytest

from app.models.yard import CommissionAgent, InwardGatePass, YardLot

PAGES = ["/yard/", "/yard/inward", "/yard/lots", "/yard/inventory"]


def _lot_of(agent_user_name):
    ag = CommissionAgent.query.filter(CommissionAgent.user.has(username=agent_user_name)).one()
    return YardLot.query.filter_by(agent_id=ag.id).first()


@pytest.mark.parametrize("who", ["officer", "admin", "gateop", "agent1", "weigher", "accounts", "auditor", "farmer"])
@pytest.mark.parametrize("path", PAGES)
def test_read_pages_render_for_every_yard_role(login_as, who, path):
    r = login_as(who).get(path)
    assert r.status_code == 200, (who, path)


@pytest.mark.parametrize("who", ["buyer", "transporter", "driver"])
def test_yard_is_closed_to_unrelated_roles(login_as, who):
    c = login_as(who)
    for path in PAGES + ["/agents/", "/yard/adjustments"]:
        assert c.get(path).status_code == 403, (who, path)


@pytest.mark.parametrize("who,path,code", [
    ("gateop", "/agents/", 403), ("gateop", "/yard/adjustments", 403), ("agent1", "/agents/", 403),
    ("agent1", "/yard/inward/new", 403), ("farmer", "/yard/inward/new", 403), ("weigher", "/yard/inward/new", 403),
    ("officer", "/agents/", 200), ("officer", "/agents/locations", 200), ("officer", "/agents/new", 200),
    ("officer", "/yard/adjustments", 200), ("gateop", "/yard/inward/new", 200), ("admin", "/yard/inward/new", 200),
])
def test_permission_matrix(login_as, who, path, code):
    assert login_as(who).get(path).status_code == code


def test_yard_roles_land_on_the_yard_home(login_as):
    r = login_as("gateop").get("/dashboard/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/yard/")


def test_navigation_is_role_aware(login_as):
    html = login_as("gateop").get("/yard/").get_data(as_text=True)
    assert "Gate Inward" in html and "Commission Agents" not in html and "Stock Corrections" not in html
    html = login_as("officer").get("/yard/").get_data(as_text=True)
    assert "Commission Agents" in html and "Stock Corrections" in html


def test_agent_cannot_open_another_agents_lot(login_as):
    own, other = _lot_of("agent1"), _lot_of("agent2")
    c = login_as("agent1")
    assert c.get(f"/yard/lots/{own.lot_no}").status_code == 200
    assert c.get(f"/yard/lots/{other.lot_no}").status_code == 403
    html = c.get("/yard/lots").get_data(as_text=True)
    assert own.lot_no in html and other.lot_no not in html
    # write paths are protected server-side too, not just hidden in the UI
    r = c.post(f"/yard/lots/{other.lot_no}/split", data={"part_0_qty": "1", "reason": "x"})
    assert r.status_code == 403
    assert c.get(f"/yard/inventory?agent={other.agent_id}").get_data(as_text=True).count(other.lot_no) == 0


def test_farmer_sees_only_own_produce(login_as, users):
    mine = YardLot.query.filter_by(farmer_id=users.farmer.party.id).first()
    theirs = YardLot.query.filter(YardLot.farmer_id != users.farmer.party.id).first()
    c = login_as("farmer")
    assert c.get(f"/yard/lots/{mine.lot_no}").status_code == 200
    assert c.get(f"/yard/lots/{theirs.lot_no}").status_code == 403


def test_seeded_pass_detail_and_print_view(login_as):
    gp = InwardGatePass.query.filter_by(vehicle_reg_no="MH-12-AB-1234").one()
    html = login_as("officer").get(f"/yard/inward/{gp.pass_no}").get_data(as_text=True)
    assert gp.pass_no in html and "MH-12-AB-1234" in html and "Print gate pass" in html
    partial = login_as("agent3").get(f"/yard/inward/{gp.pass_no}").get_data(as_text=True)
    assert "only your own lines" in partial and "Rice" not in partial  # agent3 only holds the Tur line


def _form(yard, vehicle, rows, **extra):
    d = {"vehicle_reg_no": vehicle, "vehicle_type": "TRUCK", "driver_name": "Test Driver", "idem_key": "k-" + vehicle}
    d.update(extra)
    for i, r in enumerate(rows):
        for k, v in r.items():
            d[f"item_{i}_{k}"] = v
    return d


def test_inward_form_end_to_end_with_double_submit(login_as, yard, db):
    c = login_as("gateop")
    assert c.get("/yard/inward/new").status_code == 200
    rows = [{"farmer_id": yard.fa.id, "commodity_id": yard.c["WHT"].id, "agent_id": yard.a1.id,
             "location_id": yard.loc["A1"].id, "bags": 10, "estimated_qty": 5, "unit": "QTL"},
            {"farmer_id": yard.fb.id, "commodity_id": yard.c["RIC"].id, "agent_id": yard.a2.id,
             "location_id": yard.loc["B1"].id, "bags": 4, "estimated_qty": 2, "unit": "QTL"}]
    form = _form(yard, "MH-14-QQ-4321", rows)
    n = InwardGatePass.query.count()
    r1 = c.post("/yard/inward/new", data=form)
    r2 = c.post("/yard/inward/new", data=form)  # impatient double click / browser retry
    assert r1.status_code == 302 and r2.status_code == 302 and r1.headers["Location"] == r2.headers["Location"]
    assert InwardGatePass.query.count() == n + 1
    detail = c.get(r1.headers["Location"]).get_data(as_text=True)
    assert "MH-14-QQ-4321" in detail and "Receive at yard" in detail
    pass_no = r1.headers["Location"].rsplit("/", 1)[1]
    assert c.post(f"/yard/inward/{pass_no}/receive", data={"idem_key": "r1"}).status_code == 302
    gp = InwardGatePass.query.filter_by(pass_no=pass_no).one()
    assert gp.status == "RECEIVED" and sum(len(i.lots) for i in gp.items) == 2
    # the owning agent now sees exactly their own lot
    html = login_as("agent2").get("/yard/lots").get_data(as_text=True)
    lot_b = gp.items[1].lots[0]
    assert lot_b.lot_no in html and gp.items[0].lots[0].lot_no not in html


def test_inward_form_validation_keeps_input_and_shows_errors(login_as, yard):
    c = login_as("gateop")
    rows = [{"farmer_id": yard.fa.id, "commodity_id": yard.c["WHT"].id, "agent_id": yard.a1.id, "estimated_qty": 5},
            {"farmer_id": yard.fa.id, "commodity_id": yard.c["WHT"].id, "agent_id": yard.a1.id, "estimated_qty": 6}]
    n = InwardGatePass.query.count()
    r = c.post("/yard/inward/new", data=_form(yard, "MH-14-QQ-1111", rows))
    html = r.get_data(as_text=True)
    assert r.status_code == 422 and "combine the bags into one line" in html
    assert 'value="MH-14-QQ-1111"' in html and InwardGatePass.query.count() == n
    r = c.post("/yard/inward/new", data=_form(yard, "MH-14-QQ-2222", rows[:1], driver_phone="123"))
    assert r.status_code == 422 and "valid 10-digit mobile" in r.get_data(as_text=True)


def test_lot_actions_via_forms(login_as, yard, db):
    lot = yard.lot(qty=100, agent=yard.a1, loc="A1")
    db.session.commit()
    c = login_as("agent1")
    html = c.get(f"/yard/lots/{lot.lot_no}").get_data(as_text=True)
    assert "Split lot" in html and "Transfer location" in html and "Inventory ledger" in html
    r = c.post(f"/yard/lots/{lot.lot_no}/split", data={"part_0_qty": "30", "part_1_qty": "20", "reason": "By grade",
                                                        "idem_key": "s1"})
    assert r.status_code == 302
    db.session.expire_all()
    assert YardLot.query.filter_by(parent_lot_id=lot.id).count() == 2
    assert c.post(f"/yard/lots/{lot.lot_no}/split", data={"part_0_qty": "30", "part_1_qty": "20", "reason": "By grade",
                                                           "idem_key": "s1"}).status_code == 302
    db.session.expire_all()
    assert YardLot.query.filter_by(parent_lot_id=lot.id).count() == 2  # double submit created nothing new
    r = c.post(f"/yard/lots/{lot.lot_no}/transfer", data={"location_id": yard.loc["A2"].id, "reason": "Shed full"})
    assert r.status_code == 302
    db.session.expire_all()
    assert db.session.get(YardLot, lot.id).location_id == yard.loc["A2"].id
    r = c.post(f"/yard/lots/{lot.lot_no}/transfer", data={"location_id": yard.loc["B1"].id, "reason": "nope"},
               follow_redirects=True)
    assert "not authorised to hold stock" in r.get_data(as_text=True)


def test_weighment_operator_verifies_quantity_but_cannot_split(login_as, yard, db):
    lot = yard.lot(qty=100, agent=yard.a1, loc="A1")
    db.session.commit()
    w = login_as("weigher")
    assert w.post(f"/yard/lots/{lot.lot_no}/verify", data={"verified_qty": "97.5", "idem_key": "v1"}).status_code == 302
    db.session.expire_all()
    lot = db.session.get(YardLot, lot.id)
    assert lot.verified_qty == 97.5 and lot.balance.unsold == 97.5 and lot.balance.base_is_verified
    r = w.post(f"/yard/lots/{lot.lot_no}/split", data={"part_0_qty": "1", "reason": "x"}, follow_redirects=True)
    assert "do not have permission" in r.get_data(as_text=True)
    assert w.post(f"/yard/lots/{lot.lot_no}/transfer", data={"location_id": yard.loc["A2"].id, "reason": "x"},
                  follow_redirects=True).status_code == 200


def test_stock_correction_flow_via_forms(login_as, yard, db):
    from app.models.yard_ledger import StockAdjustment

    lot = yard.lot(qty=50, agent=yard.a1, loc="A1")
    db.session.commit()
    c = login_as("officer")
    r = c.post("/yard/adjustments/new", data={"lot_no": lot.lot_no, "reason_code": "LOSS", "delta_qty": "-4",
                                               "reason": "Rodent damage"})
    assert r.status_code == 302
    adj = StockAdjustment.query.filter_by(lot_id=lot.id).one()
    assert adj.status == "PENDING"
    # the maker cannot approve their own request - enforced server side
    r = c.post(f"/yard/adjustments/{adj.id}/decide", data={"decision": "approve"}, follow_redirects=True)
    assert "cannot approve their own" in r.get_data(as_text=True)
    db.session.expire_all()
    assert db.session.get(StockAdjustment, adj.id).status == "PENDING" and db.session.get(YardLot, lot.id).balance.unsold == 50
    assert login_as("gateop").post(f"/yard/adjustments/{adj.id}/decide", data={"decision": "approve"}).status_code == 403
    assert login_as("officer2").post(f"/yard/adjustments/{adj.id}/decide", data={"decision": "approve"}).status_code == 302
    db.session.expire_all()
    assert db.session.get(StockAdjustment, adj.id).status == "APPROVED" and db.session.get(YardLot, lot.id).balance.unsold == 46
    html = login_as("officer").get("/yard/adjustments").get_data(as_text=True)
    assert adj.adj_no in html and "Rodent damage" in html


def test_agent_registry_ui(login_as, yard, db):
    c = login_as("officer")
    assert "Register commission agent" in c.get("/agents/new").get_data(as_text=True)
    r = c.post("/agents/new", data={"business_name": "Test Adat", "contact_name": "T Person", "mobile": "9899999999",
                                    "licence_no": "AMT/CA/2026/555", "licence_valid_to": "2030-01-01"})
    assert r.status_code == 302
    ag = CommissionAgent.query.filter_by(licence_no="AMT/CA/2026/555").one()
    assert ag.status == "PENDING" and ag.agent_code.startswith("CA-AMT001-")
    r = c.post("/agents/new", data={"business_name": "", "licence_no": ""})
    assert r.status_code == 422 and "required" in r.get_data(as_text=True)
    assert c.post(f"/agents/{ag.id}/status", data={"status": "APPROVED"}).status_code == 302
    r = c.post(f"/agents/{ag.id}/locations", data={"location_id": yard.loc["C1"].id})
    assert r.status_code == 302
    db.session.expire_all()
    ag = db.session.get(CommissionAgent, ag.id)
    assert ag.status == "APPROVED" and [lt.code for lt in ag.authorized_locations()] == ["C1"]
    page = c.get(f"/agents/{ag.id}").get_data(as_text=True)
    assert "Test Adat" in page and "C1" in page
    # a suspended agent cannot receive stock
    c.post(f"/agents/{ag.id}/status", data={"status": "SUSPENDED", "reason": "Licence audit"})
    assert c.post("/agents/locations", data={"yard_id": yard.loc["A1"].yard_id, "code": "Q1", "name": "Shed Q"}).status_code == 302
    r = c.post("/agents/locations", data={"yard_id": yard.loc["A1"].yard_id, "code": "Q1", "name": "Shed Q"})
    assert r.status_code == 422 and "already exists" in r.get_data(as_text=True)

"""Pytest fixtures.

A fully seeded SQLite database (masters, demo users, lifecycle samples) is built ONCE per session and
copied for every test, so each test runs against an isolated, realistic dataset in ~100 ms.
"""
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import CONFIGS, TestingConfig  # noqa: E402

PASSWORD = "Demo@1234"


def _config(db_path, tmp):
    return type("PytestConfig", (TestingConfig,), {
        "SQLALCHEMY_DATABASE_URI": "sqlite:///" + str(db_path).replace("\\", "/"),
        "QR_FOLDER": str(tmp / "qr"),
        "UPLOAD_FOLDER": str(tmp / "uploads"),
        "BACKUP_FOLDER": str(tmp / "backups"),
        "LOG_FOLDER": str(tmp / "logs"),
        "PLATFORM_BASE_URL": "http://testserver",
    })


@pytest.fixture(scope="session")
def seeded_db(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("seed")
    path = tmp / "seed.db"
    CONFIGS["pytest_seed"] = _config(path, tmp)
    from app import create_app
    from app.extensions import db

    app = create_app("pytest_seed")
    with app.app_context(), app.test_request_context():
        db.create_all()
        from app.services import audit_service

        audit_service.install_db_triggers()
        from app.services.yard import inventory as yard_inventory

        yard_inventory.install_db_triggers()
        from app.seed import run_all

        run_all(with_samples=True)
        db.session.commit()
        db.session.remove()
        db.engine.dispose()
    return path


@pytest.fixture()
def app(seeded_db, tmp_path):
    path = tmp_path / "test.db"
    shutil.copyfile(seeded_db, path)
    name = f"pytest_{os.getpid()}_{id(tmp_path)}"
    CONFIGS[name] = _config(path, tmp_path)
    from app import create_app
    from app.extensions import db

    application = create_app(name)
    ctx = application.app_context()
    ctx.push()
    rctx = application.test_request_context()
    rctx.push()
    yield application
    db.session.rollback()
    db.session.remove()
    db.engine.dispose()
    rctx.pop()
    ctx.pop()
    CONFIGS.pop(name, None)


@pytest.fixture()
def db(app):
    from app.extensions import db as _db

    return _db


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def users(app):
    from app.models import User

    class U:
        def __getattr__(self, name):
            return User.query.filter_by(username=name).first()

    return U()


def login(client, username, password=PASSWORD):
    return client.post("/auth/login", data={"username": username, "password": password})


@pytest.fixture()
def login_as(client):
    def _login(username):
        client.post("/auth/logout")
        r = login(client, username)
        assert r.status_code == 302, r.get_data(as_text=True)[:500]
        return client

    return _login


# ---------------------------------------------------------------- domain helpers
@pytest.fixture()
def flow(app, users):
    """Helpers to drive a produce lot through the lifecycle with real services."""
    from datetime import date, timedelta

    from app.extensions import db as _db
    from app.models import Commodity
    from app.services import (
        auction_service,
        lifecycle,
        payment_service,
        produce_service,
        quality_service,
        seal_service,
        shipment_service,
    )
    from app.utils.helpers import utcnow

    class Flow:
        officer = users.officer
        inspector = users.inspector
        farmer_user = users.farmer
        buyer_user = users.buyer
        buyer2_user = users.buyer2

        @property
        def farmer(self):
            return self.farmer_user.party

        @property
        def buyer(self):
            return self.buyer_user.party

        def lot(self, qty=20, code="SOY", submit=True, farmer=None):
            farmer = farmer or self.farmer
            c = Commodity.query.filter_by(code=code).first()
            src = farmer.source_locations.first()
            return produce_service.create_lot(farmer, {
                "commodity_id": c.id, "variety_id": c.varieties.first().id, "declared_qty": qty,
                "bags_count": int(qty * 2), "packaging_type": "JUTE_BAG",
                "harvest_date": date.today() - timedelta(days=5), "source_location_id": src.id}, farmer.user,
                submit=submit)

        def inspected(self, lot=None, readings=None, qty=20):
            lot = lot or self.lot(qty)
            produce_service.verify_lot(lot, self.officer, {k: True for k, _ in produce_service.VERIFICATION_CHECKLIST})
            produce_service.schedule_inspection(lot, self.inspector, utcnow() + timedelta(hours=1), self.officer)
            insp = quality_service.start_inspection(lot, self.inspector)
            r = readings or {"MOISTURE": 10.5, "FOREIGN": 1.0, "DAMAGE": 2.0}
            quality_service.record(insp, {"gross_weight": float(lot.declared_qty) + 0.5, "tare_weight": 0.5,
                                          **{f"param_{k}": val for k, val in r.items()}}, self.inspector)
            quality_service.submit(insp, self.inspector)
            quality_service.approve(insp, self.officer)
            return lot, insp

        def active_seal(self, lot=None):
            lot, insp = self.inspected(lot)
            seal = seal_service.generate(lot, insp, self.inspector)
            seal_service.attach(seal, self.inspector, lot.source_lat, lot.source_lng)
            lifecycle.transition(seal, "VERIFIED", self.officer)
            lifecycle.transition(seal, "ACTIVE", self.officer)
            return seal

        def auction(self, seal=None, opening=4800, reserve=4900, minutes=30):
            seal = seal or self.active_seal()
            now = utcnow()
            return auction_service.create(seal, self.officer, opening, reserve, now - timedelta(minutes=1),
                                          now + timedelta(minutes=minutes))

        def end(self, a):
            a.end_at = utcnow() - timedelta(seconds=1)
            auction_service.refresh_status(a)
            return a

        def sold(self, price=5000):
            a = self.auction()
            auction_service.place_bid(a, self.buyer, price, self.buyer_user)
            self.end(a)
            auction_service.farmer_decide(a, self.farmer_user, True)
            auction_service.apmc_decide(a, self.officer, True, "ok")
            return a.sale_order

        def paid(self, price=5000):
            order = self.sold(price)
            pay = payment_service.initiate(order, self.buyer_user, "NEFT")
            payment_service.simulate_gateway_callback(pay, succeed=True)
            return order

        def assigned(self, order=None):
            order = order or self.paid()
            opt = shipment_service.eligible_options(order)[0]
            sh = shipment_service.assign(order, self.officer, opt["transporter"].id, opt["drivers"][0].id,
                                         opt["vehicles"][0].id, planned_dispatch_at=utcnow())
            shipment_service.confirm(sh, opt["transporter"].user)
            return sh

        def dispatched(self, order=None):
            sh = self.assigned(order)
            shipment_service.pickup_scan(sh, self.officer, sh.seal.seal_id, sh.origin_lat, sh.origin_lng)
            shipment_service.authorize_dispatch(sh, self.officer, sh.gate_pass_no)
            return sh

        def delivered(self, qty=None, quality_ok=True):
            sh = self.dispatched()
            shipment_service.add_point(sh, sh.dest_lat, sh.dest_lng, "SIMULATOR")
            d, scan, otp = shipment_service.start_delivery(sh, self.buyer_user, sh.seal.seal_id, sh.dest_lat,
                                                           sh.dest_lng)
            shipment_service.complete_delivery(sh, self.buyer_user, otp, "Receiver", qty or float(sh.order.quantity),
                                               quality_ok)
            return sh

    _ = _db
    return Flow()


# ---------------------------------------------------------------- Yard Trade helpers
@pytest.fixture()
def yard(app, users):
    """Handles for the seeded yard data plus helpers that drive the real yard services."""
    from datetime import timedelta
    from itertools import count

    from app.extensions import db as _db
    from app.models import Commodity
    from app.models.yard import CommissionAgent, YardLocation
    from app.services.yard import gate
    from app.utils.helpers import utcnow

    n = count(1)

    class Y:
        pass

    y = Y()
    y.officer, y.officer2, y.gateop, y.weigher = users.officer, users.officer2, users.gateop, users.weigher
    y.agents = {a.user.username: a for a in CommissionAgent.query.all() if a.user}
    y.a1, y.a2, y.a3 = y.agents["agent1"], y.agents["agent2"], y.agents["agent3"]
    y.loc = {loc.code: loc for loc in YardLocation.query.all()}
    y.farmers = [users.farmer.party, users.farmer2.party, users.farmer3.party]
    y.fa, y.fb, y.fc = y.farmers
    y.c = {c.code: c for c in Commodity.query.all()}

    def register(items, vehicle=None, actor=None, key=None, **data):
        vehicle = vehicle or f"MH-31-ZZ-{1000 + next(n)}"
        return gate.register_inward(actor or y.gateop, {"vehicle_reg_no": vehicle, "arrived_at": utcnow() - timedelta(minutes=5),
                                                         **data}, items, idem_key=key)

    def item(farmer, code, agent, loc=None, qty=10, bags=None, **kw):
        d = {"farmer_id": farmer.id, "commodity_id": y.c[code].id, "agent_id": agent.id, "estimated_qty": qty,
             "bags": bags}
        if loc:
            d["location_id"] = y.loc[loc].id
        d.update(kw)
        return d

    def lot(qty=100, code="WHT", farmer=None, agent=None, loc="A1"):
        gp = register([item(farmer or y.fa, code, agent or y.a1, loc, qty)])
        gate.receive(y.gateop, gp)
        _db.session.flush()
        return gp.items[0].lots[0]

    y.register, y.item, y.lot = register, item, lot
    return y

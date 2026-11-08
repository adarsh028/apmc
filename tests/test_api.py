"""REST API: auth, scopes, keys, lookups, bidding, webhook, devices, OpenAPI."""
import pytest

from app.integrations.devices.base import device_payload, sign_reading


@pytest.fixture()
def key_for(app, db):
    from app.services import apikey_service

    def make(user, scopes=("read",)):
        _, plaintext = apikey_service.generate(user, f"test-{user.username}", list(scopes))
        db.session.commit()
        return {"Authorization": f"Bearer {plaintext}"}

    return make


def test_health_and_docs(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200 and r.json["database"] is True
    spec = client.get("/api/v1/openapi.json").json
    assert spec["openapi"].startswith("3.") and "/seals/scan" in spec["paths"] and len(spec["paths"]) >= 20
    assert client.get("/api/docs").status_code == 200
    assert client.get("/api/v1/docs").status_code == 200


def test_auth_required_and_bad_key(client):
    assert client.get("/api/v1/me").status_code == 401
    r = client.get("/api/v1/me", headers={"Authorization": "Bearer apmc_dead_beef"})
    assert r.status_code == 401 and r.json["error"] == "unauthorized"


def test_api_key_lifecycle_and_audit(client, users, key_for, db):
    from app.models import ApiKey, AuditLog
    from app.services import apikey_service

    h = key_for(users.buyer)
    r = client.get("/api/v1/me", headers=h)
    assert r.status_code == 200 and r.json["role"] == "buyer" and r.json["scopes"] == ["read"]
    assert AuditLog.query.filter(AuditLog.category == "API", AuditLog.user_id == users.buyer.id).count() >= 1
    key = ApiKey.query.filter_by(user_id=users.buyer.id).first()
    assert key.last_used_at is not None
    assert key.key_hash != h["Authorization"][7:]  # only the hash is stored
    apikey_service.revoke(key)
    db.session.commit()
    assert client.get("/api/v1/me", headers=h).status_code == 401


def test_scope_enforcement(client, users, key_for):
    from app.models import Auction

    h = key_for(users.buyer, ("read",))
    a = Auction.query.filter_by(status="LIVE").first()
    r = client.post(f"/api/v1/auctions/{a.id}/bids", json={"amount": 99999}, headers=h)
    assert r.status_code == 403 and "write" in r.json["message"]
    hf = key_for(users.farmer, ("write",))
    r = client.post(f"/api/v1/auctions/{a.id}/bids", json={"amount": 99999}, headers=hf)
    assert r.status_code == 403  # role


def test_lookups(client, users, key_for):
    from app.models import Seal

    h = key_for(users.officer)
    assert client.get("/api/v1/commodities", headers=h).json["items"]
    lots = client.get("/api/v1/lots?per_page=2", headers=h).json
    assert lots["per_page"] == 2 and lots["total"] >= 5
    lot_no = client.get("/api/v1/lots?status=SEALED", headers=h).json["items"][0]["lot_no"]
    assert client.get(f"/api/v1/lots/{lot_no}", headers=h).json["history"]
    seal = Seal.query.first()
    sj = client.get(f"/api/v1/seals/{seal.uid_code}", headers=h).json
    assert sj["seal_id"] == seal.seal_id and sj["integrity"]["ok"] and sj["events"]
    assert client.get("/api/v1/seals/NOPE", headers=h).status_code == 404
    orders = client.get("/api/v1/orders", headers=h).json
    assert orders["total"] >= 2
    o = client.get(f"/api/v1/orders/{orders['items'][0]['order_no']}", headers=h).json
    assert "settlements" in o and "payment" in o
    assert client.get("/api/v1/ledger/verify", headers=h).json["ok"]


def test_farmer_sees_only_own_lots(client, users, key_for):
    h = key_for(users.farmer2)
    items = client.get("/api/v1/lots?per_page=100", headers=h).json["items"]
    assert items and all(i["farmer_code"] == users.farmer2.party.farmer_code for i in items)


def test_farmer_creates_lot(client, users, key_for):
    h = key_for(users.farmer, ("write",))
    src = users.farmer.party.source_locations.first()
    r = client.post("/api/v1/lots", json={"commodity": "TUR", "declared_qty": 12, "source_location_id": src.id,
                                          "submit": True}, headers=h)
    assert r.status_code == 201 and r.json["status"] == "SUBMITTED"
    r = client.post("/api/v1/lots", json={"commodity": "TUR", "declared_qty": -1, "source_location_id": src.id},
                    headers=h)
    assert r.status_code == 422 and "declared_qty" in r.json["details"]


def test_bid_and_proxy_via_api(client, users, key_for):
    from app.models import Auction

    a = Auction.query.filter_by(status="LIVE").first()
    h = key_for(users.buyer, ("write",))
    snap = client.get(f"/api/v1/auctions/{a.id}", headers=h).json
    assert "reserve_price" not in snap
    r = client.post(f"/api/v1/auctions/{a.id}/bids", json={"amount": snap["min_next_bid"]}, headers=h)
    assert r.status_code == 201 and r.json["auction"]["leading"]
    r = client.post(f"/api/v1/auctions/{a.id}/bids", json={"amount": 1}, headers=h)
    assert r.status_code == 422
    r = client.post(f"/api/v1/auctions/{a.id}/proxy", json={"max_amount": snap["min_next_bid"] + 500}, headers=h)
    assert r.status_code == 201
    live = client.get("/api/v1/auctions?status=LIVE", headers=h).json
    assert any(x["id"] == a.id for x in live["items"])


def test_payment_webhook_endpoint(client, flow, db):
    from app.services import payment_service

    order = flow.sold()
    pay = payment_service.initiate(order, flow.buyer_user, "NEFT")
    db.session.commit()
    payload, sig = payment_service.gateway().build_webhook(pay.gateway_order_id, pay.txn_no, pay.amount, True)
    assert client.post("/api/v1/payments/webhook", json=payload,
                       headers={"X-Gateway-Signature": "bad"}).status_code == 400
    r = client.post("/api/v1/payments/webhook", json=payload, headers={"X-Gateway-Signature": sig})
    assert r.status_code == 200 and r.json["status"] == "SUCCESS" and r.json["escrow"] == "HELD"
    r = client.post("/api/v1/payments/webhook", json=payload, headers={"X-Gateway-Signature": sig})
    assert r.status_code == 200  # idempotent


def test_device_scan_and_tracking(client, users, flow, key_for, db):
    sh = flow.dispatched()
    db.session.commit()
    h = key_for(users.driver, ("device",))
    r = client.post("/api/v1/seals/scan", json={"code": sh.seal.seal_id, "scan_type": "CHECKPOINT",
                                                "shipment_no": sh.shipment_no, "lat": sh.origin_lat,
                                                "lng": sh.origin_lng}, headers=h)
    assert r.status_code == 200 and r.json["result"] == "VALID"
    r = client.post(f"/api/v1/shipments/{sh.shipment_no}/points", json={"lat": sh.dest_lat, "lng": sh.dest_lng,
                                                                       "speed": 45}, headers=h)
    assert r.status_code == 201 and r.json["shipment_status"] == "IN_TRANSIT"
    assert client.post(f"/api/v1/shipments/{sh.shipment_no}/points", json={"lat": 1}, headers=h).status_code == 422
    track = client.get(f"/api/v1/shipments/{sh.shipment_no}/track", headers=h).json
    assert track["points"] and track["seal_id"] == sh.seal.seal_id
    hr = key_for(users.driver, ("read",))
    assert client.post(f"/api/v1/shipments/{sh.shipment_no}/points", json={"lat": 1, "lng": 1},
                       headers=hr).status_code == 403


def test_weighbridge_device(client, users, key_for):
    h = key_for(users.inspector, ("device",))
    plaintext = h["Authorization"][7:]
    body = {"device_id": "WB-07", "gross_kg": 2550.5, "tare_kg": 50, "captured_at": "2026-11-09T10:00:00",
            "vehicle": "MH27AB1234"}
    body["signature"] = sign_reading(plaintext, device_payload(body["device_id"], body["gross_kg"], body["tare_kg"],
                                                               body["captured_at"], body["vehicle"]))
    r = client.post("/api/v1/devices/weighbridge", json=body, headers=h)
    assert r.status_code == 201 and r.json["net_kg"] == 2500.5
    body["gross_kg"] = 9999
    assert client.post("/api/v1/devices/weighbridge", json=body, headers=h).status_code == 401


def test_report_snapshot_api(client, users, key_for, db):
    from datetime import date

    from app.services import report_service

    rec = report_service.generate("DMS", users.officer.apmc_id, date.today(), date.today(), users.officer)
    db.session.commit()
    j = client.get(f"/api/v1/reports/{rec.report_no}", headers=key_for(users.officer)).json
    assert j["checksum"] == rec.data_checksum and len(j["rows"]) == 14
    assert client.get(f"/api/v1/reports/{rec.report_no}", headers=key_for(users.farmer)).status_code == 403


def test_session_key_creation(login_as, client):
    c = login_as("transporter")
    r = c.post("/api/v1/keys", json={"name": "tracker", "scopes": ["device"]})
    assert r.status_code == 201 and r.json["key"].startswith("apmc_")
    me = client.get("/api/v1/me", headers={"Authorization": f"Bearer {r.json['key']}"})
    assert me.status_code == 200 and me.json["scopes"] == ["device"]


def test_admin_minted_key_works_with_api(client, users, db):
    from app.services import admin_service

    _, plaintext = admin_service.create_api_key(users.admin, "gate-scanner", users.officer.id, ["read", "devices"])
    db.session.commit()
    me = client.get("/api/v1/me", headers={"Authorization": f"Bearer {plaintext}"})
    assert me.status_code == 200 and set(me.json["scopes"]) == {"read", "device"}

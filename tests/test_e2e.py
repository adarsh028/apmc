"""End-to-end: all 18 steps of the proposed transaction workflow through the real services.

Farmer Registration → Government UID & APMC Verification → Produce Registration at Source → Inspection &
Weighing → Quality Grading → Digital Seal Generation → Online Listing → Remote Buyer Bidding → Farmer Acceptance
→ Sale Order Generation → Buyer Payment Authorization → Transport Assignment → Source Pickup Verification →
Dispatch → In-Transit Tracking → Buyer Delivery Verification → Farmer Payment Settlement → APMC Audit & Reporting
"""
from datetime import date, timedelta

from app.integrations.gps.simulator import simulate_trip
from app.integrations.kyc.simulated import verhoeff_digit


def test_full_workflow(app, users, db):
    from app.models import AuditLog, Commodity, LedgerEntry, SourceLocation
    from app.services import (
        auction_service,
        audit_service,
        auth_service,
        kyc_service,
        ledger_service,
        lifecycle,
        party_service,
        payment_service,
        produce_service,
        quality_service,
        report_service,
        seal_service,
        shipment_service,
    )
    from app.utils.helpers import utcnow

    officer, inspector, buyer_user = users.officer, users.inspector, users.buyer
    apmc_id = officer.apmc_id

    # 1. Farmer registration
    u = auth_service.register({"username": "e2efarmer", "full_name": "Ganesh Pawar", "phone": "9876500011",
                               "password": "E2e#Pass123", "confirm_password": "E2e#Pass123"}, role="farmer",
                              apmc_id=apmc_id)
    farmer = party_service.create_farmer(u, {"full_name": "Ganesh Pawar", "mobile": "9876500011", "village": "Tiwsa",
                                             "district": "Amravati", "state": "Maharashtra"}, apmc_id)
    party_service.add_landholding(farmer, {"survey_no": "77/1", "area_hectare": 3, "village": "Tiwsa"}, u)
    party_service.add_bank_account("farmer", farmer.id, {"holder_name": "Ganesh Pawar", "account_no": "30987654321",
                                                         "ifsc": "SBIN0001234"}, u)
    # 2. Government UID & APMC verification
    aadhaar = "27654321098"
    kv = kyc_service.verify(farmer, "AADHAAR", aadhaar + verhoeff_digit(aadhaar), u, consent=True)
    assert kv.status == "VERIFIED" and kv.masked_value.startswith("XXXX-XXXX-")
    party_service.set_party_status(farmer, "APPROVED", officer)
    assert farmer.status == "APPROVED" and farmer.apmc_reg_no
    src = SourceLocation(apmc_id=apmc_id, farmer_id=farmer.id, location_type="FARM", name="Pawar farm", lat=20.91,
                         lng=77.91, status="APPROVED")
    db.session.add(src)
    db.session.flush()

    # 3. Produce registration at source
    soy = Commodity.query.filter_by(code="SOY").first()
    lot = produce_service.create_lot(farmer, {"commodity_id": soy.id, "variety_id": soy.varieties.first().id,
                                              "declared_qty": 30, "bags_count": 60, "source_location_id": src.id,
                                              "harvest_date": date.today() - timedelta(days=3)}, u, submit=True)
    produce_service.verify_lot(lot, officer, {k: True for k, _ in produce_service.VERIFICATION_CHECKLIST})
    produce_service.schedule_inspection(lot, inspector, utcnow() + timedelta(hours=2), officer)

    # 4-5. Inspection, weighing & grading (weighbridge reading + lab test)
    ticket = quality_service.ingest_weighbridge("WB-01", 3080, 50, utcnow().isoformat(), "MH27AA1111", lot)
    insp = quality_service.start_inspection(lot, inspector)
    lt = quality_service.request_lab_test(insp, inspector, ["OIL"])
    quality_service.complete_lab_test(lt, inspector, {"OIL": 19.5})
    quality_service.record(insp, {"weighbridge_ticket_id": ticket.id, "param_MOISTURE": 10.8, "param_FOREIGN": 1.1,
                                  "param_DAMAGE": 2.2, "lat": 20.91, "lng": 77.91}, inspector)
    assert float(insp.net_weight) == 30.3 and insp.final_grade.code == "FAQ" and insp.result == "PASS"
    quality_service.submit(insp, inspector)
    quality_service.approve(insp, officer)
    assert lot.status == "INSPECTED" and float(lot.net_qty) == 30.3

    # 6. Digital seal generation (+ physical attachment, verification, activation)
    seal = seal_service.generate(lot, insp, inspector, "QR")
    seal_service.attach(seal, inspector, 20.91, 77.91, labels=60)
    lifecycle.transition(seal, "VERIFIED", officer)
    lifecycle.transition(seal, "ACTIVE", officer)

    # 7. Online listing
    now = utcnow()
    a = auction_service.create(seal, officer, 4850, 4900, now - timedelta(minutes=1), now + timedelta(minutes=30))
    assert seal.status == "LISTED"

    # 8. Remote buyer bidding
    auction_service.place_bid(a, users.buyer2.party, 4900, users.buyer2)
    auction_service.place_bid(a, buyer_user.party, 5050, buyer_user)
    a.end_at = utcnow() - timedelta(seconds=1)
    auction_service.refresh_status(a)
    assert a.status == "AWAITING_FARMER" and seal.status == "AUCTIONED"

    # 9. Farmer acceptance (+ APMC approval) → 10. sale order generation
    auction_service.farmer_decide(a, u, True)
    auction_service.apmc_decide(a, officer, True, "Market rate")
    order = a.sale_order
    assert order.status == "PAYMENT_PENDING" and seal.status == "SOLD" and float(order.unit_price) == 5050

    # 11. Buyer payment authorization (escrow)
    pay = payment_service.initiate(order, buyer_user, "NEFT")
    payment_service.simulate_gateway_callback(pay, succeed=True)
    assert seal.status == "PAYMENT_AUTHORIZED" and pay.escrow_status == "HELD"

    # 12. Transport assignment
    opt = shipment_service.eligible_options(order)[0]
    sh = shipment_service.assign(order, officer, opt["transporter"].id, opt["drivers"][0].id, opt["vehicles"][0].id,
                                 planned_dispatch_at=utcnow())
    shipment_service.confirm(sh, opt["transporter"].user)

    # 13. Source pickup verification → 14. dispatch
    scan = shipment_service.pickup_scan(sh, inspector, seal.uid_code, 20.91, 77.91, method="UID")
    assert scan.result == "VALID"
    checklist = shipment_service.gate_checklist(sh)
    assert all(ok for _, ok, _ in checklist), checklist
    shipment_service.authorize_dispatch(sh, officer, sh.gate_pass_no)
    assert seal.status == "DISPATCHED"

    # 15. In-transit tracking
    for lat, lng in list(simulate_trip(sh.route_waypoints, steps=6))[1:]:
        shipment_service.add_point(sh, lat, lng, "SIMULATOR")
    assert seal.status == "IN_TRANSIT" and sh.deviation_count == 0

    # 16. Buyer delivery verification (seal scan + OTP + POD)
    d, scan, otp = shipment_service.start_delivery(sh, buyer_user, seal.seal_id, sh.dest_lat, sh.dest_lng)
    shipment_service.complete_delivery(sh, buyer_user, otp, "Sanjay Agrawal", 30.3, True, "Good")

    # 17. Farmer payment settlement (automatic after verified delivery)
    db.session.commit()
    assert order.status == "SETTLED" and seal.status == "COMPLETED" and lot.status == "COMPLETED"
    farmer_st = next(s for s in order.settlements if s.beneficiary_type == "FARMER")
    assert farmer_st.status == "PAID" and farmer_st.net_amount == order.farmer_net
    expected_net = round(30.3 * 5050 - 30.3 * 8 - 30.3 * 3, 2)
    assert abs(float(order.farmer_net) - expected_net) < 0.01

    # 18. APMC audit & reporting
    ledger = ledger_service.verify_chain()
    assert ledger["ok"]
    events = {e.event_type for e in LedgerEntry.query.filter(LedgerEntry.entity_ref == seal.seal_id)}
    assert {"SEAL_GENERATED", "SEAL_DISPATCHED", "SEAL_DELIVERED", "SEAL_COMPLETED"} <= events
    assert LedgerEntry.query.filter_by(event_type="SETTLEMENT").count() >= 2
    assert audit_service.verify_chain()[0]
    assert AuditLog.query.filter_by(entity_type="Seal", entity_id=str(seal.id)).count() >= 10
    fps = report_service.generate("FPS", apmc_id, date.today(), date.today(), officer, {"order": order.order_no})
    fields = dict((r[0], r[1]) for r in fps.snapshot["rows"])
    assert fields["Net Amount"] == float(order.farmer_net) and fields["Settlement Status"] == "PAID"
    slr = report_service.generate("SLR", apmc_id, date.today(), date.today(), officer, {"seal": seal.seal_id})
    statuses = [r[3] for r in slr.snapshot["rows"]]
    for st in ("GENERATED", "VERIFIED", "ACTIVE", "LISTED", "AUCTIONED", "SOLD", "PAYMENT_AUTHORIZED", "DISPATCHED",
               "IN_TRANSIT", "DELIVERED", "COMPLETED"):
        assert st in statuses

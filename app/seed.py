"""Demo / master data. Lifecycle sample data is created through the real services so it is consistent."""
from datetime import date, timedelta

from app.extensions import db
from app.integrations.kyc.simulated import gstin_check_char, verhoeff_digit
from app.models import (
    Apmc,
    ApprovalRule,
    Commodity,
    Department,
    FeeConfig,
    Gate,
    Grade,
    GradeSpec,
    KycRegistryRecord,
    MarketSetting,
    MarketYard,
    NotificationTemplate,
    QualityParameter,
    RolePermission,
    SourceLocation,
    User,
    Variety,
    Warehouse,
)
from app.services import auth_service, kyc_service, party_service, settings_service
from app.utils.crypto import uid_token
from app.utils.helpers import utcnow
from app.utils.permissions import DEFAULT_ROLE_PERMISSIONS, Role

DEMO_PASSWORD = "Demo@1234"


def aadhaar(n11: str) -> str:
    return n11 + verhoeff_digit(n11)


def gstin(state, pan, entity="1"):
    first = f"{state}{pan}{entity}Z"
    return first + gstin_check_char(first)


COMMODITIES = [
    # code, name, hi, mr, category, msp, varieties, params[(code,name,min,max,higher_better,lab)], grades{code:(rank,{param:limit})}
    ("SOY", "Soybean", "सोयाबीन", "सोयाबीन", "OILSEED", 4892, ["JS-335", "JS-9560", "MAUS-71"],
     [("MOISTURE", "Moisture", 0, 30, False, False), ("FOREIGN", "Foreign matter", 0, 20, False, False),
      ("DAMAGE", "Damaged grains", 0, 30, False, False), ("OIL", "Oil content", 10, 25, True, True)],
     {"FAQ": (1, {"MOISTURE": 12, "FOREIGN": 2, "DAMAGE": 3}), "B": (2, {"MOISTURE": 14, "FOREIGN": 4, "DAMAGE": 6}),
      "C": (3, {"MOISTURE": 16, "FOREIGN": 6, "DAMAGE": 10})}),
    ("COT", "Cotton (Kapas)", "कपास", "कापूस", "FIBRE", 7121, ["H-4", "Bunny Bt", "RCH-2"],
     [("MOISTURE", "Moisture", 0, 30, False, False), ("TRASH", "Trash content", 0, 20, False, False),
      ("STAPLE", "Staple length (mm)", 15, 40, True, False)],
     {"A": (1, {"MOISTURE": 8, "TRASH": 2, "STAPLE": 28}), "B": (2, {"MOISTURE": 10, "TRASH": 4, "STAPLE": 26}),
      "C": (3, {"MOISTURE": 12, "TRASH": 6, "STAPLE": 22})}),
    ("TUR", "Tur (Arhar)", "अरहर", "तूर", "PULSE", 7550, ["BSMR-736", "ICPL-87119"],
     [("MOISTURE", "Moisture", 0, 30, False, False), ("FOREIGN", "Foreign matter", 0, 20, False, False),
      ("DAMAGE", "Damaged / weevilled", 0, 30, False, False)],
     {"FAQ": (1, {"MOISTURE": 12, "FOREIGN": 2, "DAMAGE": 3}), "B": (2, {"MOISTURE": 13, "FOREIGN": 3, "DAMAGE": 5})}),
    ("WHT", "Wheat", "गेहूं", "गहू", "CEREAL", 2425, ["Lokwan", "Sharbati", "HD-2967"],
     [("MOISTURE", "Moisture", 0, 30, False, False), ("FOREIGN", "Foreign matter", 0, 20, False, False),
      ("BROKEN", "Shrivelled & broken", 0, 30, False, False)],
     {"FAQ": (1, {"MOISTURE": 12, "FOREIGN": 0.75, "BROKEN": 6}), "B": (2, {"MOISTURE": 14, "FOREIGN": 2, "BROKEN": 10})}),
    ("RIC", "Rice", "चावल", "तांदूळ", "CEREAL", 2300, ["Basmati", "Sona Masuri", "Kolam"],
     [("MOISTURE", "Moisture", 0, 30, False, False), ("BROKEN", "Broken grains", 0, 30, False, False)],
     {"FAQ": (1, {"MOISTURE": 14, "BROKEN": 5}), "B": (2, {"MOISTURE": 16, "BROKEN": 10})}),
    ("JWR", "Jowar (Sorghum)", "ज्वार", "ज्वारी", "CEREAL", 3371, ["Maldandi", "Hybrid"],
     [("MOISTURE", "Moisture", 0, 30, False, False), ("FOREIGN", "Foreign matter", 0, 20, False, False)],
     {"FAQ": (1, {"MOISTURE": 12, "FOREIGN": 2}), "B": (2, {"MOISTURE": 14, "FOREIGN": 4})}),
    ("ONI", "Onion", "प्याज", "कांदा", "VEGETABLE", None, ["Red Nashik", "Pusa Red"],
     [("SIZE", "Bulb size (mm)", 10, 100, True, False), ("DAMAGE", "Damaged / sprouted", 0, 50, False, False)],
     {"A": (1, {"SIZE": 55, "DAMAGE": 2}), "B": (2, {"SIZE": 45, "DAMAGE": 5}), "C": (3, {"SIZE": 35, "DAMAGE": 10})}),
]

TEMPLATES_HI = {
    "seal.status": ("सील {seal_id}: {status}", "लॉट {lot_no} की सील {seal_id} अब {status} है। {note}"),
    "settlement.paid": ("भुगतान जमा", "ऑर्डर {order_no} के लिए ₹{amount} आपके खाते {account} में जमा। संदर्भ {ref}।"),
    "auction.closed_farmer": ("नीलामी बंद - निर्णय आवश्यक", "नीलामी {auction_no} ₹{price}/{unit} पर बंद हुई। {deadline} से पहले स्वीकार या अस्वीकार करें।"),
    "lot.verified": ("लॉट सत्यापित", "लॉट {lot_no} APMC द्वारा सत्यापित। निरीक्षण निर्धारित किया जाएगा।"),
}
TEMPLATES_MR = {
    "seal.status": ("सील {seal_id}: {status}", "लॉट {lot_no} ची सील {seal_id} आता {status} आहे. {note}"),
    "settlement.paid": ("रक्कम जमा", "ऑर्डर {order_no} साठी ₹{amount} आपल्या खात्यात {account} जमा. संदर्भ {ref}."),
    "auction.closed_farmer": ("लिलाव बंद - निर्णय आवश्यक", "लिलाव {auction_no} ₹{price}/{unit} वर बंद झाला. {deadline} पूर्वी स्वीकारा किंवा नाकारा."),
    "lot.verified": ("लॉट सत्यापित", "लॉट {lot_no} APMC ने सत्यापित केला. तपासणी निश्चित केली जाईल."),
}


def seed_masters():
    settings_service.ensure_defaults()
    if not RolePermission.query.first():
        for role, perms in DEFAULT_ROLE_PERMISSIONS.items():
            for p in perms:
                db.session.add(RolePermission(role=role, permission=p))
    apmc = Apmc.query.filter_by(code="AMT001").first()
    if apmc is None:
        apmc = Apmc(code="AMT001", name="Agricultural Produce Market Committee, Amravati", district="Amravati",
                    state="Maharashtra", address="Market Yard, Amravati 444601", phone="0721-2662000",
                    email="apmc.amravati@example.gov.in", lat=20.9320, lng=77.7523, licence_no="MSAMB/AMT/001")
        db.session.add(apmc)
        db.session.flush()
        yard = MarketYard(apmc_id=apmc.id, code="MY1", name="Main Market Yard", address="Badnera Road", lat=20.9300,
                          lng=77.7600)
        db.session.add(yard)
        db.session.flush()
        db.session.add_all([Gate(yard_id=yard.id, code="G1", name="Gate 1 (Inward)", gate_type="IN", lat=20.9302, lng=77.7598),
                            Gate(yard_id=yard.id, code="G2", name="Gate 2 (Dispatch)", gate_type="OUT", lat=20.9298, lng=77.7605)])
        db.session.add(Warehouse(apmc_id=apmc.id, code="WH1", name="APMC Godown No. 1", operator="APMC Amravati",
                                 capacity_mt=5000, lat=20.9290, lng=77.7610, wdra_reg_no="WDRA-MH-1024"))
        for d in ("Market Operations", "Quality Control", "Accounts", "Vigilance"):
            db.session.add(Department(apmc_id=apmc.id, name=d))
        apmc2 = Apmc(code="NGP001", name="Agricultural Produce Market Committee, Nagpur (Kalamna)", district="Nagpur",
                     state="Maharashtra", address="Kalamna Market, Nagpur 440035", lat=21.1702, lng=79.1270)
        db.session.add(apmc2)
    db.session.flush()
    from app.models.farmer import BankAccount

    for a in Apmc.query.all():
        if not BankAccount.query.filter_by(owner_type="apmc", owner_id=a.id).first():
            party_service.add_bank_account("apmc", a.id, {"holder_name": f"{a.name} Market Fund",
                                                          "account_no": f"1100{a.id:02d}5566778", "ifsc": "MAHB0000123"},
                                           None)

    for code, name, hi, mr, cat, msp, varieties, params, grades in COMMODITIES:
        if Commodity.query.filter_by(code=code).first():
            continue
        c = Commodity(code=code, name=name, name_hi=hi, name_mr=mr, category=cat, unit="QTL", msp_per_unit=msp,
                      perishable=(cat == "VEGETABLE"))
        db.session.add(c)
        db.session.flush()
        for v in varieties:
            db.session.add(Variety(commodity_id=c.id, name=v))
        pmap = {}
        for pcode, pname, pmin, pmax, hib, lab in params:
            p = QualityParameter(commodity_id=c.id, code=pcode, name=pname, unit="mm" if "mm" in pname else "%",
                                 min_value=pmin, max_value=pmax, higher_is_better=hib, lab_only=lab, mandatory=not lab)
            db.session.add(p)
            db.session.flush()
            pmap[pcode] = p
        for gcode, (rank, specs) in grades.items():
            g = Grade(commodity_id=c.id, code=gcode, name={"FAQ": "Fair Average Quality", "A": "Grade A", "B": "Grade B",
                                                         "C": "Grade C"}.get(gcode, gcode), rank=rank)
            db.session.add(g)
            db.session.flush()
            for pcode, lim in specs.items():
                db.session.add(GradeSpec(grade_id=g.id, parameter_id=pmap[pcode].id, limit_value=lim))
    db.session.flush()

    for a in Apmc.query.all():
        if not FeeConfig.query.filter_by(apmc_id=a.id).first():
            db.session.add(FeeConfig(apmc_id=a.id, commodity_id=None, market_fee_pct=1.05, supervision_cess_pct=0.05,
                                     farmer_deduction_pct=0, handling_per_unit=8, weighing_per_unit=3,
                                     transport_rate_per_km_unit=0.9, gst_pct_on_fee=0,
                                     effective_from=date(2025, 4, 1)))
            onion = Commodity.query.filter_by(code="ONI").first()
            db.session.add(FeeConfig(apmc_id=a.id, commodity_id=onion.id, market_fee_pct=0.8, supervision_cess_pct=0.05,
                                     handling_per_unit=6, weighing_per_unit=2, transport_rate_per_km_unit=1.1,
                                     effective_from=date(2025, 4, 1)))
            db.session.add(MarketSetting(apmc_id=a.id, commodity_id=None, min_increment=10, auction_duration_minutes=60,
                                         anti_snipe_seconds=60, farmer_accept_hours=24, quantity_tolerance_pct=1,
                                         min_deposit_pct=5))
            for stage, role, desc in (("FARMER_APPROVAL", Role.APMC_OFFICER, "Approve farmer registration"),
                                      ("LOT_VERIFICATION", Role.APMC_OFFICER, "Verify produce lot at source"),
                                      ("INSPECTION_APPROVAL", Role.APMC_OFFICER, "Approve inspection report (maker-checker)"),
                                      ("SEAL_ACTIVATION", Role.APMC_OFFICER, "Activate digital seal"),
                                      ("AUCTION_RESULT", Role.APMC_OFFICER, "Approve auction result"),
                                      ("DISPATCH", Role.APMC_OFFICER, "Authorize dispatch at gate"),
                                      ("SETTLEMENT_RELEASE", Role.ACCOUNTS, "Release held settlements")):
                db.session.add(ApprovalRule(apmc_id=a.id, stage=stage, required_role=role, description=desc))

    for event, (subj, body) in TEMPLATES_HI.items():
        if not NotificationTemplate.query.filter_by(event=event, lang="hi").first():
            db.session.add(NotificationTemplate(event=event, channel="IN_APP", lang="hi", subject=subj, body=body))
            db.session.add(NotificationTemplate(event=event, channel="SMS", lang="hi", subject=subj, body=body))
    for event, (subj, body) in TEMPLATES_MR.items():
        if not NotificationTemplate.query.filter_by(event=event, lang="mr").first():
            db.session.add(NotificationTemplate(event=event, channel="IN_APP", lang="mr", subject=subj, body=body))
            db.session.add(NotificationTemplate(event=event, channel="SMS", lang="mr", subject=subj, body=body))
    try:
        from app.services import compliance_service

        compliance_service.ensure_default_rules()
    except ImportError:
        pass
    db.session.commit()
    return apmc


def _user(username, role, full_name, phone, email, apmc_id, designation=None, lang="en"):
    u = User.query.filter_by(username=username).first()
    if u:
        return u
    return auth_service.register({"username": username, "full_name": full_name, "phone": phone, "email": email,
                                  "password": DEMO_PASSWORD, "designation": designation, "preferred_lang": lang},
                                 role=role, created_by=User.query.filter_by(role=Role.ADMIN).first() or True,
                                 apmc_id=apmc_id)


def seed_users(apmc):
    admin = User.query.filter_by(username="admin").first()
    if admin is None:
        admin = auth_service.register({"username": "admin", "full_name": "System Administrator", "phone": "9000000001",
                                       "email": "admin@apmc.example", "password": DEMO_PASSWORD}, role=Role.ADMIN,
                                      created_by=True, apmc_id=None)
    for u in (admin,):
        u.must_change_password = False
    staff = [
        ("officer", Role.APMC_OFFICER, "Rajesh Deshmukh", "9000000002", "officer@apmc.example", "Market Secretary"),
        ("officer2", Role.APMC_OFFICER, "Sunita Patil", "9000000003", "officer2@apmc.example", "Assistant Secretary"),
        ("inspector", Role.INSPECTOR, "Anil Wankhede", "9000000004", "inspector@apmc.example", "Grading Inspector"),
        ("inspector2", Role.INSPECTOR, "Kavita Thakare", "9000000005", "inspector2@apmc.example", "Grading Inspector"),
        ("accounts", Role.ACCOUNTS, "Prakash Bhonde", "9000000006", "accounts@apmc.example", "Accounts Officer"),
        ("auditor", Role.AUDITOR, "Meena Kulkarni", "9000000007", "auditor@apmc.example", "Internal Auditor"),
    ]
    for un, role, name, phone, email, desig in staff:
        u = _user(un, role, name, phone, email, apmc.id, desig)
        u.must_change_password = False
    db.session.flush()

    # ---- farmers
    farmers = []
    for i, (un, name, village, lat, lng, lang) in enumerate([
        ("farmer", "Ramesh Gawande", "Bhatkuli", 20.9606, 77.6418, "mr"),
        ("farmer2", "Shalini Ingle", "Walgaon", 21.0058, 77.7012, "hi"),
        ("farmer3", "Vitthal Raut", "Nandgaon Peth", 21.0423, 77.8231, "en"),
    ]):
        u = _user(un, Role.FARMER, name, f"98220000{i+1:02d}", f"{un}@farmers.example", apmc.id, lang=lang)
        u.must_change_password = False
        f = u.party
        if f is None:
            f = party_service.create_farmer(u, {"full_name": name, "mobile": u.phone, "village": village,
                                                "taluka": "Amravati", "district": "Amravati", "state": "Maharashtra",
                                                "pincode": "444601", "gender": "M" if i != 1 else "F",
                                                "category": "SMALL", "dob": date(1975 + i * 5, 6, 15)}, apmc.id)
            aid = aadhaar(f"23456789{i:03d}")
            db.session.add(KycRegistryRecord(id_type="AADHAAR", token=uid_token("AADHAAR", aid), name=name))
            kyc_service.verify(f, "AADHAAR", aid, u, consent=True)
            party_service.add_landholding(f, {"survey_no": f"{110 + i}/2", "village": village, "area_hectare": 2.5 + i,
                                              "irrigation": "Well", "lat": lat, "lng": lng}, u)
            party_service.add_bank_account("farmer", f.id, {"holder_name": name, "account_no": f"3012456789{i:02d}",
                                                            "ifsc": "SBIN0001234"}, u)
            db.session.add(SourceLocation(apmc_id=apmc.id, farmer_id=f.id, location_type="FARM",
                                          name=f"{name.split()[1]} farm, {village}", village=village, lat=lat, lng=lng,
                                          address=f"Sy.No. {110 + i}/2, {village}, Amravati", status="APPROVED",
                                          approved_at=utcnow()))
            officer = User.query.filter_by(username="officer").first()
            party_service.set_party_status(f, "APPROVED", officer)
        farmers.append(f)

    # ---- buyers
    buyers = []
    for i, (un, biz, contact, btype, lat, lng, addr) in enumerate([
        ("buyer", "Vidarbha Agro Traders", "Sanjay Agrawal", "TRADER", 21.1458, 79.0882, "Itwari, Nagpur 440002"),
        ("buyer2", "Sahyadri Oil Mills Pvt Ltd", "Neha Joshi", "PROCESSOR", 20.7002, 77.0082, "MIDC Akola 444104"),
        ("buyer3", "Deccan Exports LLP", "Imran Shaikh", "EXPORTER", 19.9975, 73.7898, "Nashik 422001"),
    ]):
        u = _user(un, Role.BUYER, contact, f"97660000{i+1:02d}", f"{un}@traders.example", apmc.id)
        u.must_change_password = False
        b = u.party
        if b is None:
            b = party_service.create_buyer(u, {"buyer_type": btype, "entity_type": "ORGANIZATION", "business_name": biz,
                                               "contact_name": contact, "mobile": u.phone, "address": addr,
                                               "district": addr.split()[-2] if len(addr.split()) > 1 else "",
                                               "state": "Maharashtra", "lat": lat, "lng": lng,
                                               "licence_no": f"AMT/TR/{2024}/{100 + i}",
                                               "licence_valid_from": date(2024, 4, 1),
                                               "licence_valid_to": date.today() + timedelta(days=365 * 2),
                                               "licence_category": "A"}, apmc.id)
            pan = ["AAAFV", "AABCS", "AAFFD"][i] + f"{1234 + i}" + "K"
            pan = pan[:3] + ("F" if i != 1 else "C") + pan[4:]
            kyc_service.verify(b, "PAN", pan, u, consent=True)
            kyc_service.verify(b, "GSTIN", gstin("27", pan), u, consent=True)
            party_service.add_bank_account("buyer", b.id, {"holder_name": biz, "account_no": f"5010023456{i:02d}",
                                                           "ifsc": "HDFC0000456"}, u)
            accounts = User.query.filter_by(username="accounts").first()
            party_service.record_deposit(b, 500000, f"NEFT-DEP-{i+1}", accounts)
            party_service.set_credit_limit(b, 2000000, User.query.filter_by(username="officer").first(), "Initial limit")
            party_service.set_party_status(b, "APPROVED", User.query.filter_by(username="officer").first())
        buyers.append(b)

    # ---- transporter / driver / vehicle
    tu = _user("transporter", Role.TRANSPORTER, "Gajanan Roadlines", "9665000001", "transporter@logistics.example", apmc.id)
    tu.must_change_password = False
    t = tu.party
    if t is None:
        t = party_service.create_transporter(tu, {"name": "Gajanan Roadlines", "contact_name": "Gajanan Mohod",
                                                  "mobile": tu.phone, "address": "Transport Nagar, Amravati"}, apmc.id)
        tpan = "AAFFG4321K"
        kyc_service.verify(t, "PAN", tpan, tu, consent=True)
        party_service.add_bank_account("transporter", t.id, {"holder_name": "Gajanan Roadlines",
                                                             "account_no": "60123456789", "ifsc": "UBIN0531234"}, tu)
        officer = User.query.filter_by(username="officer").first()
        party_service.set_party_status(t, "APPROVED", officer)
        du = _user("driver", Role.DRIVER, "Sandeep Chavhan", "9665000002", "driver@logistics.example", apmc.id)
        du.must_change_password = False
        for j, (name, dl, reg) in enumerate([("Sandeep Chavhan", "MH27 20150012345", "MH27BX4521"),
                                             ("Mahesh Kale", "MH27 20180067890", "MH27BY7788")]):
            d = party_service.add_driver(t, {"name": name, "mobile": f"96650000{j+2:02d}", "dl_number": dl,
                                             "dl_class": "HGMV", "dl_valid_to": date.today() + timedelta(days=900),
                                             "user_id": du.id if j == 0 else None}, tu)
            kyc_service.verify(d, "AADHAAR", aadhaar(f"34567890{j:03d}"), tu, consent=True)
            kyc_service.verify(d, "DL", dl, tu, consent=True)
            party_service.set_party_status(d, "APPROVED", officer)
            v = party_service.add_vehicle(t, {"reg_no": reg, "vehicle_type": "TRUCK", "capacity_kg": 9000 + j * 6000,
                                              "insurance_valid_to": date.today() + timedelta(days=200),
                                              "fitness_valid_to": date.today() + timedelta(days=400),
                                              "permit_type": "STATE", "permit_valid_to": date.today() + timedelta(days=300),
                                              "rc_valid_to": date.today() + timedelta(days=3000),
                                              "gps_device_id": f"GPS-{reg}"}, tu)
            party_service.set_party_status(v, "APPROVED", officer)
    db.session.commit()
    return farmers, buyers, t


def seed_lifecycle_samples(apmc, farmers, buyers, transporter):
    """Drive real services to produce lots in every lifecycle stage."""
    from app.models.produce import ProduceLot
    from app.services import (
        auction_service,
        payment_service,
        produce_service,
        quality_service,
        seal_service,
        shipment_service,
    )
    from app.services import lifecycle as lc

    if ProduceLot.query.count():
        return
    officer = User.query.filter_by(username="officer").first()
    inspector = User.query.filter_by(username="inspector").first()
    soy = Commodity.query.filter_by(code="SOY").first()
    tur = Commodity.query.filter_by(code="TUR").first()
    cot = Commodity.query.filter_by(code="COT").first()
    checklist = {k: True for k, _ in produce_service.VERIFICATION_CHECKLIST}

    def mk_lot(farmer, commodity, qty, submit=True):
        src = farmer.source_locations.first()
        return produce_service.create_lot(farmer, {
            "commodity_id": commodity.id, "variety_id": commodity.varieties.first().id, "declared_qty": qty,
            "bags_count": int(qty * 2), "packaging_type": "JUTE_BAG", "harvest_date": date.today() - timedelta(days=10),
            "expected_sale_date": date.today() + timedelta(days=5), "source_location_id": src.id,
            "storage_condition": "Covered shed, dry"}, farmer.user, submit=submit)

    def to_sealed(lot, readings):
        produce_service.verify_lot(lot, officer, checklist, "Field verified")
        produce_service.schedule_inspection(lot, inspector, utcnow() + timedelta(minutes=10), officer)
        insp = quality_service.start_inspection(lot, inspector)
        gross = float(lot.declared_qty) + 0.6
        quality_service.record(insp, {"gross_weight": gross, "tare_weight": 0.5, "lat": lot.source_lat,
                                      "lng": lot.source_lng, **{f"param_{k}": v for k, v in readings.items()}}, inspector)
        quality_service.submit(insp, inspector)
        quality_service.approve(insp, officer, "OK")
        seal = seal_service.generate(lot, insp, inspector, "QR")
        seal_service.attach(seal, inspector, lot.source_lat, lot.source_lng, labels=lot.bags_count or 1)
        lc.transition(seal, "VERIFIED", officer, note="Seal verified")
        lc.transition(seal, "ACTIVE", officer, note="Seal activated")
        return seal

    soy_r = {"MOISTURE": 10.5, "FOREIGN": 1.2, "DAMAGE": 2.0}
    # 1) Completed lifecycle
    lot1 = mk_lot(farmers[0], soy, 40)
    seal1 = to_sealed(lot1, soy_r)
    now = utcnow()
    a1 = auction_service.create(seal1, officer, 4900, 5000, now - timedelta(minutes=30), now + timedelta(minutes=30))
    auction_service.place_bid(a1, buyers[0], 5000, buyers[0].user)
    auction_service.place_bid(a1, buyers[1], 5100, buyers[1].user)
    auction_service.place_bid(a1, buyers[0], 5150, buyers[0].user)
    a1.end_at = utcnow() - timedelta(seconds=1)
    auction_service.refresh_status(a1)
    auction_service.farmer_decide(a1, farmers[0].user, True)
    auction_service.apmc_decide(a1, officer, True, "Price in line with market")
    order1 = a1.sale_order
    pay1 = payment_service.initiate(order1, buyers[0].user, "NEFT")
    payment_service.simulate_gateway_callback(pay1, succeed=True)
    opt = shipment_service.eligible_options(order1)[0]
    sh1 = shipment_service.assign(order1, officer, opt["transporter"].id, opt["drivers"][0].id, opt["vehicles"][0].id,
                                  planned_dispatch_at=utcnow())
    shipment_service.confirm(sh1, transporter.user)
    shipment_service.pickup_scan(sh1, opt["drivers"][0].user or officer, seal1.seal_id, lot1.source_lat, lot1.source_lng)
    shipment_service.authorize_dispatch(sh1, officer, sh1.gate_pass_no, 20.9298, 77.7605)
    from app.integrations.gps.simulator import simulate_trip

    for la, ln in list(simulate_trip(sh1.route_waypoints, steps=8))[1:]:
        shipment_service.add_point(sh1, la, ln, "SIMULATOR")
    d, scan, otp = shipment_service.start_delivery(sh1, buyers[0].user, seal1.seal_id, sh1.dest_lat, sh1.dest_lng)
    shipment_service.complete_delivery(sh1, buyers[0].user, otp, "Sanjay Agrawal", float(order1.quantity), True,
                                       "Good condition", lat=sh1.dest_lat, lng=sh1.dest_lng)

    # 2) Live auction
    lot2 = mk_lot(farmers[1], soy, 25)
    seal2 = to_sealed(lot2, {"MOISTURE": 11.8, "FOREIGN": 1.8, "DAMAGE": 2.5})
    a2 = auction_service.create(seal2, officer, 4850, 4950, utcnow() - timedelta(minutes=5), utcnow() + timedelta(hours=6))
    auction_service.place_bid(a2, buyers[1], 4850, buyers[1].user)

    # 3) Sealed & active, ready to list
    lot3 = mk_lot(farmers[2], tur, 18)
    to_sealed(lot3, {"MOISTURE": 11, "FOREIGN": 1.5, "DAMAGE": 2})

    # 4) Paid, awaiting transport
    lot4 = mk_lot(farmers[0], cot, 30)
    seal4 = to_sealed(lot4, {"MOISTURE": 7.5, "TRASH": 1.8, "STAPLE": 29})
    a4 = auction_service.create(seal4, officer, 7100, 7150, utcnow() - timedelta(minutes=20), utcnow() + timedelta(minutes=20))
    auction_service.place_bid(a4, buyers[2], 7200, buyers[2].user)
    a4.end_at = utcnow() - timedelta(seconds=1)
    auction_service.refresh_status(a4)
    auction_service.farmer_decide(a4, farmers[0].user, True)
    auction_service.apmc_decide(a4, officer, True, "Approved")
    pay4 = payment_service.initiate(a4.sale_order, buyers[2].user, "RTGS")
    payment_service.simulate_gateway_callback(pay4, succeed=True)

    # 5) Submitted lot awaiting verification; 6) draft
    mk_lot(farmers[1], tur, 12)
    mk_lot(farmers[2], soy, 8, submit=False)
    db.session.commit()


def run_all(with_samples=True):
    apmc = seed_masters()
    farmers, buyers, t = seed_users(apmc)
    if with_samples:
        seed_lifecycle_samples(apmc, farmers, buyers, t)
    from app.seed_yard import seed_yard

    seed_yard(apmc, farmers, with_samples=with_samples)
    db.session.commit()

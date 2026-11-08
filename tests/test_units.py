"""Pure / near-pure unit tests: validators, crypto, geo, fees, grading, anomaly model, ledger, audit, settings."""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.integrations.anomaly.rules import RuleBasedAnomalyModel
from app.integrations.blockchain.simulated import merkle_root
from app.integrations.kyc.simulated import (
    gstin_check_char,
    name_similarity,
    validate_format,
    verhoeff_digit,
    verhoeff_valid,
)
from app.utils.geo import distance_from_route_km, haversine_km, interpolate_route, route_length_km


# ------------------------------------------------------------------ KYC validators
def test_verhoeff_round_trip():
    base = "23456789012"
    full = base + verhoeff_digit(base)
    assert verhoeff_valid(full)
    bad = full[:-1] + str((int(full[-1]) + 1) % 10)
    assert not verhoeff_valid(bad)


@pytest.mark.parametrize("id_type,value,ok", [
    ("PAN", "ABCPK1234F", True),
    ("PAN", "ABCXK1234F", False),  # 4th char must be entity type
    ("PAN", "ABC1K1234F", False),
    ("VOTER", "ABC1234567", True),
    ("DL", "MH27 20150012345", True),
    ("DL", "MH2720150", False),
    ("RC", "MH27BX4521", True),
    ("FARMER_ID", "MH1234567890", True),
])
def test_format_validation(id_type, value, ok):
    assert validate_format(id_type, value)[0] is ok


def test_aadhaar_requires_checksum():
    base = "23456789012"
    good = base + verhoeff_digit(base)
    bad = base + str((int(verhoeff_digit(base)) + 1) % 10)
    assert validate_format("AADHAAR", good)[0]
    ok, err = validate_format("AADHAAR", bad)
    assert not ok and "Verhoeff" in err
    assert not validate_format("AADHAAR", "123456789012")[0]  # cannot start with 0/1


def test_gstin_check_digit():
    first = "27ABCPK1234F1Z"
    good = first + gstin_check_char(first)
    assert validate_format("GSTIN", good)[0]
    wrong = first + ("A" if good[-1] != "A" else "B")
    assert not validate_format("GSTIN", wrong)[0]


def test_name_similarity():
    assert name_similarity("Ramesh Gawande", "RAMESH GAWANDE") == 100
    assert name_similarity("Ramesh Gawande", "Suresh Patil") == 0
    assert 0 < name_similarity("Ramesh B Gawande", "Ramesh Gawande") < 100


def test_masking_and_token_never_raw(app):
    from app.utils.crypto import mask_value, uid_token

    assert mask_value("234567890123", id_type="AADHAAR") == "XXXX-XXXX-0123"
    assert mask_value("ABCPK1234F") == "XXXXXX234F"
    t1, t2 = uid_token("AADHAAR", "2345 6789 0123"), uid_token("AADHAAR", "234567890123")
    assert t1 == t2 and len(t1) == 64 and "234567890123" not in t1
    assert uid_token("PAN", "234567890123") != t1  # type-salted


def test_kyc_service_stores_only_mask(app, users, db):
    from app.integrations.kyc.simulated import verhoeff_digit as vd
    from app.services import kyc_service

    farmer = users.farmer3.party
    raw = "29876543210" + vd("29876543210")
    kv = kyc_service.verify(farmer, "AADHAAR", raw, users.farmer3, consent=True)
    db.session.flush()
    assert kv.status == "VERIFIED"
    assert kv.masked_value.endswith(raw[-4:]) and raw not in kv.masked_value
    row = db.session.execute(text("SELECT * FROM kyc_verifications WHERE id=:i"), {"i": kv.id}).mappings().first()
    assert all(raw not in str(v) for v in row.values())
    from app.services.errors import ValidationError

    with pytest.raises(ValidationError):
        kyc_service.verify(farmer, "AADHAAR", raw, users.farmer3, consent=False)


def test_kyc_duplicate_identity_rejected(app, users):
    from app.services import kyc_service

    pan = "AAAFV1234K"  # already verified for buyer (seed)
    kv = kyc_service.verify(users.buyer2.party, "PAN", pan, users.buyer2, consent=True)
    assert kv.status == "REJECTED" and "already registered" in kv.remarks


# ------------------------------------------------------------------ crypto
def test_sign_verify_and_tamper(app):
    from app.utils.crypto import canonical_json, decrypt_field, encrypt_field, sign, verify_signature

    data = canonical_json({"b": 2, "a": 1})
    assert data == '{"a":1,"b":2}'
    sig, kid = sign(data, "seal")
    assert verify_signature(data, sig, "seal")
    assert not verify_signature(data.replace("2", "3"), sig, "seal")
    assert kid.startswith("seal-")
    enc = encrypt_field("123456789012")
    assert enc != "123456789012" and decrypt_field(enc) == "123456789012"
    assert decrypt_field("garbage") is None


def test_merkle_root():
    from app.utils.crypto import sha256_hex

    a, b, c = sha256_hex("a"), sha256_hex("b"), sha256_hex("c")
    assert merkle_root([a]) == a
    assert merkle_root([a, b]) == sha256_hex(a + b)
    assert merkle_root([a, b, c]) == sha256_hex(sha256_hex(a + b) + sha256_hex(c + c))
    assert merkle_root([a, b]) != merkle_root([b, a])


# ------------------------------------------------------------------ geo
def test_geo():
    d = haversine_km(20.9320, 77.7523, 21.1458, 79.0882)  # Amravati -> Nagpur ~ 140 km
    assert 130 < d < 150
    route = [(20.0, 77.0), (21.0, 77.0)]
    assert distance_from_route_km((20.5, 77.0), route) < 0.01
    assert 9 < distance_from_route_km((20.5, 77.1), route) < 12
    pts = interpolate_route(route, 4)
    assert len(pts) == 5 and pts[0] == (20.0, 77.0) and pts[-1] == (21.0, 77.0)
    assert 110 < route_length_km(route) < 112


# ------------------------------------------------------------------ fees
def test_fee_compute():
    from app.services.fee_service import compute

    snap = {"market_fee_pct": "1.05", "supervision_cess_pct": "0.05", "farmer_deduction_pct": "0",
            "handling_per_unit": "8", "weighing_per_unit": "3", "transport_rate_per_km_unit": "0.9",
            "gst_pct_on_fee": "0"}
    r = compute(40, 5000, snap, distance_km=100)
    assert r["gross_amount"] == Decimal("200000.00")
    assert r["market_fee"] == Decimal("2100.00")
    assert r["statutory_charges"] == Decimal("100.00")
    assert r["transport_charges"] == Decimal("3600.00")
    assert r["buyer_payable"] == Decimal("205800.00")
    assert r["handling_charges"] == Decimal("320.00") and r["weighing_charges"] == Decimal("120.00")
    assert r["farmer_net"] == Decimal("199560.00")
    assert r["apmc_revenue"] == Decimal("2200.00")


def test_fee_config_effective_dating(app, users, db):
    from app.models import Commodity, FeeConfig
    from app.services import fee_service

    apmc_id = users.officer.apmc_id
    soy = Commodity.query.filter_by(code="SOY").first()
    onion = Commodity.query.filter_by(code="ONI").first()
    assert fee_service.get_config(apmc_id, soy.id).commodity_id is None  # falls back to APMC default
    assert fee_service.get_config(apmc_id, onion.id).commodity_id == onion.id
    db.session.add(FeeConfig(apmc_id=apmc_id, commodity_id=soy.id, market_fee_pct=2, supervision_cess_pct=0,
                             effective_from=date(2099, 1, 1)))
    db.session.flush()
    assert fee_service.get_config(apmc_id, soy.id).commodity_id is None  # future-dated not yet effective
    assert fee_service.get_config(apmc_id, soy.id, on=date(2099, 6, 1)).market_fee_pct == 2


# ------------------------------------------------------------------ grading
def test_compute_grade(app):
    from app.models import Commodity
    from app.services.quality_service import compute_grade

    soy = Commodity.query.filter_by(code="SOY").first()
    g, _ = compute_grade(soy, {"MOISTURE": 10, "FOREIGN": 1, "DAMAGE": 2})
    assert g.code == "FAQ"
    g, _ = compute_grade(soy, {"MOISTURE": 13.5, "FOREIGN": 1, "DAMAGE": 2})
    assert g.code == "B"
    g, failures = compute_grade(soy, {"MOISTURE": 25, "FOREIGN": 1, "DAMAGE": 2})
    assert g is None and failures
    onion = Commodity.query.filter_by(code="ONI").first()
    g, _ = compute_grade(onion, {"SIZE": 60, "DAMAGE": 1})  # higher-is-better parameter
    assert g.code == "A"
    g, _ = compute_grade(onion, {"SIZE": 40, "DAMAGE": 1})
    assert g.code == "C"


# ------------------------------------------------------------------ anomaly model
def test_anomaly_model_scores():
    m = RuleBasedAnomalyModel()
    hist = [5000, 5050, 4980, 5020, 5010, 4990, 5030]
    assert not m.score_price(5040, hist).flagged
    assert m.score_price(9000, hist).flagged
    assert not m.score_price(9000, hist[:3]).flagged  # insufficient history
    assert m.score_bid_jump(8000, 5000, 4800).flagged
    assert not m.score_bid_jump(5100, 5000, 4800).flagged
    assert m.score_duplicate_scan(120, 10, 50, 30).flagged
    assert not m.score_duplicate_scan(2, 10, 50, 30).flagged
    assert m.score_route(25, 10, 3).flagged and not m.score_route(5, 10, 1).flagged
    assert m.score_quantity_mismatch(40, 37, 1).flagged and not m.score_quantity_mismatch(40, 39.8, 1).flagged
    assert m.score_payment(100, 200, 0).flagged and not m.score_payment(200, 200, 1).flagged
    assert m.score_unauthorized_change(False, True).risk == 100
    assert m.score_shill_pattern(True, 0.5, 0).flagged
    assert m.MODEL_VERSION


# ------------------------------------------------------------------ ledger
def test_ledger_tamper_detection(app, db):
    from app.services import ledger_service

    assert ledger_service.verify_chain()["ok"]
    e = ledger_service.anchor("TEST_EVENT", "test", "T-1", {"x": 1})
    db.session.flush()
    assert ledger_service.verify_payload(e, {"x": 1}) and not ledger_service.verify_payload(e, {"x": 2})
    db.session.execute(text("UPDATE ledger_entries SET payload_hash = :h WHERE id = :i"), {"h": "0" * 64, "i": e.id})
    db.session.expire_all()
    res = ledger_service.verify_chain()
    assert not res["ok"] and any("mismatch" in p["issue"] for p in res["problems"])


def test_ledger_blocks_signed(app, db):
    from app.models import LedgerBlock
    from app.services import ledger_service

    ledger_service.seal_pending_block()
    db.session.flush()
    assert LedgerBlock.query.count() >= 1
    b = LedgerBlock.query.order_by(LedgerBlock.height.desc()).first()
    db.session.execute(text("UPDATE ledger_blocks SET merkle_root = :m WHERE id = :i"), {"m": "f" * 64, "i": b.id})
    db.session.expire_all()
    assert not ledger_service.verify_chain()["ok"]


# ------------------------------------------------------------------ audit
def test_audit_append_only(app, db):
    from app.models import AuditLog
    from app.services import audit_service
    from app.services.audit_service import AuditImmutableError

    row = audit_service.log("unit_test", "SYSTEM", remarks="hello")
    db.session.commit()
    assert audit_service.verify_chain()[0]
    row.remarks = "tampered"
    with pytest.raises(AuditImmutableError):
        db.session.flush()
    db.session.rollback()
    with pytest.raises(DBAPIError):
        db.session.execute(text("UPDATE audit_logs SET remarks='x' WHERE id=:i"), {"i": row.id})
    db.session.rollback()
    with pytest.raises(DBAPIError):
        db.session.execute(text("DELETE FROM audit_logs WHERE id=:i"), {"i": row.id})
    db.session.rollback()
    assert AuditLog.query.filter_by(id=row.id).first().remarks == "hello"


def test_audit_chain_detects_tamper(app, db):
    from app.services import audit_service

    audit_service.log("a1", "SYSTEM")
    audit_service.log("a2", "SYSTEM")
    db.session.commit()
    ok, n, _ = audit_service.verify_chain()
    assert ok and n > 2
    # simulate an attacker with DB-level access who drops the trigger first
    db.session.execute(text("DROP TRIGGER IF EXISTS audit_logs_no_update"))
    db.session.execute(text("UPDATE audit_logs SET action='forged' WHERE action='a1'"))
    db.session.commit()
    db.session.expire_all()
    ok, _, broken = audit_service.verify_chain()
    assert not ok and broken is not None


# ------------------------------------------------------------------ settings & ids
def test_settings_typing(app, db):
    from app.services import settings_service

    assert settings_service.get("security.max_login_attempts") == 5
    assert isinstance(settings_service.get("logistics.route_deviation_km"), float)
    settings_service.set_value("security.max_login_attempts", 7)
    db.session.flush()
    assert settings_service.get("security.max_login_attempts") == 7
    with pytest.raises(ValueError):
        settings_service.set_value("security.max_login_attempts", "seven")
    settings_service.set_value("platform.maintenance_mode", "true")
    assert settings_service.get("platform.maintenance_mode") is True


def test_id_sequences(app, db):
    from app.utils.ids import next_id

    a, b = next_id("grievance", "TST"), next_id("grievance", "TST")
    assert a == "GRV-TST-000001" and b == "GRV-TST-000002"
    assert next_id("grievance", "OTHER").endswith("000001")

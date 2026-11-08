"""Modules 3, 4, 5 - Farmer, Buyer/Trader and Transporter/Driver/Vehicle management."""
import re
from datetime import date

from app.extensions import db
from app.integrations import get_adapter, log_call
from app.models.buyer import Buyer, BuyerLedgerEntry
from app.models.farmer import BankAccount, CropRecord, Farmer, Landholding
from app.models.transport import Driver, Transporter, Vehicle
from app.services import audit_service, notification_service
from app.services.errors import PermissionDenied, ValidationError
from app.utils.crypto import encrypt_field, mask_value
from app.utils.helpers import money, utcnow
from app.utils.ids import next_id

MOBILE_RE = re.compile(r"^[6-9]\d{9}$")
PIN_RE = re.compile(r"^\d{6}$")
REG_NO_RE = re.compile(r"^[A-Z]{2}\d{1,2}[A-Z]{0,3}\d{4}$")

ENTITY_LABEL = {"Farmer": "farmer", "Buyer": "buyer/trader", "Transporter": "transporter", "Driver": "driver",
                "Vehicle": "vehicle"}


def _code(obj):
    return getattr(obj, "farmer_code", None) or getattr(obj, "buyer_code", None) or getattr(obj, "code", None) or \
        getattr(obj, "reg_no", None)


def _require(data, fields):
    errors = {f: "Required" for f in fields if not str(data.get(f) or "").strip()}
    if errors:
        raise ValidationError("Please fill all required fields", details=errors)


def _check_mobile(m):
    if m and not MOBILE_RE.match(m):
        raise ValidationError("Mobile number must be a valid 10-digit Indian mobile", details={"mobile": "invalid"})


# ===================================================================== generic approval
TRANSITIONS = {
    "PENDING": ["APPROVED", "REJECTED"],
    "APPROVED": ["SUSPENDED", "BLACKLISTED"],
    "SUSPENDED": ["APPROVED", "BLACKLISTED"],
    "REJECTED": ["PENDING"],
    "BLACKLISTED": ["APPROVED"],
}
PERM = {"Farmer": "farmer.manage", "Buyer": "buyer.manage", "Transporter": "transport.manage",
        "Driver": "transport.manage", "Vehicle": "transport.manage"}


def set_party_status(obj, new_status, officer, reason=None):
    cls = obj.__class__.__name__
    if officer is not None and not officer.can(PERM[cls]):
        raise PermissionDenied("Not authorised")
    if new_status == "BLACKLISTED" and cls != "Buyer":
        raise ValidationError("Only buyers can be blacklisted")
    if new_status not in TRANSITIONS.get(obj.status, []):
        raise ValidationError(f"Cannot change status from {obj.status} to {new_status}")
    if new_status in ("REJECTED", "SUSPENDED", "BLACKLISTED") and not reason:
        raise ValidationError("A reason is required")
    if new_status == "APPROVED":
        from app.services import kyc_service

        required = {"Farmer": ["AADHAAR", "FARMER_ID", "VOTER", "PAN"], "Buyer": ["PAN", "GSTIN"],
                    "Transporter": ["PAN", "GSTIN", "AADHAAR"], "Driver": ["AADHAAR", "DL", "VOTER"]}.get(cls)
        if required and not kyc_service.has_verified(obj, required):
            raise ValidationError(f"Cannot approve: no verified KYC ({' / '.join(required)})")
        if cls == "Buyer" and not obj.licence_valid():
            raise ValidationError("Cannot approve: APMC trader licence missing or expired")
        if cls == "Driver" and not obj.documents_valid():
            raise ValidationError("Cannot approve: driving licence expired")
        if cls == "Vehicle" and obj.document_issues():
            raise ValidationError("Cannot approve: " + ", ".join(obj.document_issues()))
        if cls == "Farmer" and not BankAccount.query.filter_by(owner_type="farmer", owner_id=obj.id, verified=True).first():
            raise ValidationError("Cannot approve: farmer has no verified bank account")
    old = obj.status
    obj.status = new_status
    if hasattr(obj, "status_reason"):
        obj.status_reason = reason
    if new_status == "APPROVED" and hasattr(obj, "approved_by_id"):
        obj.approved_by_id = getattr(officer, "id", None)
        obj.approved_at = utcnow()
        if cls == "Farmer" and not obj.apmc_reg_no:
            obj.apmc_reg_no = next_id("apmc_reg", obj.apmc.code)
    audit_service.log(f"{cls.lower()}_{new_status.lower()}", "APPROVAL", obj, changes=[f"status:{old}->{new_status}"],
                      remarks=reason, user=officer)
    user = getattr(obj, "user", None)
    if user:
        event = {"APPROVED": "account.approved", "REJECTED": "account.rejected"}.get(new_status, "account.suspended")
        notification_service.notify(user, event, {"entity": ENTITY_LABEL[cls], "code": _code(obj),
                                                  "apmc": obj.apmc.name if hasattr(obj, "apmc") and obj.apmc else "APMC",
                                                  "reason": reason or "", "status": new_status.lower()})
    return obj


# ===================================================================== farmer
FARMER_FIELDS = ["full_name", "father_or_spouse_name", "dob", "gender", "category", "mobile", "email", "village",
                 "taluka", "district", "state", "pincode", "fpo_name"]


def create_farmer(user, data, apmc_id):
    _require(data, ["full_name", "mobile", "village", "district", "state"])
    _check_mobile(data.get("mobile"))
    if data.get("pincode") and not PIN_RE.match(data["pincode"]):
        raise ValidationError("PIN code must be 6 digits")
    if data.get("dob") and data["dob"] > date(date.today().year - 18, date.today().month, min(date.today().day, 28)):
        raise ValidationError("Farmer must be at least 18 years old")
    from app.models.apmc import Apmc

    apmc = db.session.get(Apmc, apmc_id)
    if not apmc:
        raise ValidationError("Select a valid APMC")
    f = Farmer(user_id=getattr(user, "id", None), apmc_id=apmc.id,
               farmer_code=next_id("farmer", apmc.code), status="PENDING",
               **{k: data.get(k) or None for k in FARMER_FIELDS})
    db.session.add(f)
    db.session.flush()
    audit_service.log("farmer_registered", "RECORD", f, new=f)
    return f


def update_farmer(f, data, actor):
    _check_mobile(data.get("mobile"))
    old = f.to_dict()
    for k in FARMER_FIELDS:
        if k in data:
            setattr(f, k, data.get(k) or None)
    if actor.role == "farmer" and f.status == "REJECTED":
        f.status = "PENDING"
    audit_service.log("farmer_updated", "RECORD", f, old=old, new=f, changes=audit_service.model_changes(f))
    return f


def add_landholding(f, data, actor):
    _require(data, ["survey_no", "area_hectare"])
    try:
        area = float(data["area_hectare"])
        if area <= 0 or area > 1000:
            raise ValueError
    except ValueError as exc:
        raise ValidationError("Area must be between 0 and 1000 hectares") from exc
    if Landholding.query.filter_by(survey_no=data["survey_no"], village=data.get("village")).filter(
            Landholding.farmer_id != f.id).first():
        raise ValidationError("This survey number is already registered by another farmer in the village")
    lh = Landholding(farmer_id=f.id, survey_no=data["survey_no"], khata_no=data.get("khata_no"),
                     village=data.get("village") or f.village, taluka=data.get("taluka") or f.taluka,
                     district=data.get("district") or f.district, area_hectare=area,
                     ownership_type=data.get("ownership_type") or "OWNED", irrigation=data.get("irrigation"),
                     lat=data.get("lat"), lng=data.get("lng"))
    db.session.add(lh)
    db.session.flush()
    audit_service.log("landholding_added", "RECORD", lh)
    return lh


def verify_landholding(lh, officer):
    if not officer.can("farmer.manage"):
        raise PermissionDenied("Not authorised")
    lh.verified, lh.verified_by_id = True, officer.id
    audit_service.log("landholding_verified", "APPROVAL", lh)
    return lh


def add_crop(f, data, actor):
    _require(data, ["season", "year", "commodity_id"])
    if data["season"] not in ("KHARIF", "RABI", "ZAID"):
        raise ValidationError("Invalid season")
    c = CropRecord(farmer_id=f.id, landholding_id=data.get("landholding_id") or None, season=data["season"],
                   year=int(data["year"]), commodity_id=int(data["commodity_id"]),
                   variety_id=data.get("variety_id") or None, area_hectare=data.get("area_hectare") or None,
                   sowing_date=data.get("sowing_date"), expected_harvest=data.get("expected_harvest"),
                   expected_yield_qtl=data.get("expected_yield_qtl") or None)
    if c.landholding_id and c.area_hectare:
        lh = db.session.get(Landholding, int(c.landholding_id))
        if lh and float(c.area_hectare) > float(lh.area_hectare):
            raise ValidationError("Crop area exceeds the landholding area")
    db.session.add(c)
    audit_service.log("crop_added", "RECORD", c)
    return c


def set_farmer_grade(f, grade, officer):
    if grade not in ("A", "B", "C"):
        raise ValidationError("Invalid grade")
    f.farmer_grade = grade
    audit_service.log("farmer_graded", "APPROVAL", f, remarks=grade, user=officer)
    return f


# ===================================================================== bank account
def add_bank_account(owner_type, owner_id, data, actor):
    _require(data, ["holder_name", "account_no", "ifsc"])
    acct = re.sub(r"\s", "", data["account_no"])
    ifsc = data["ifsc"].strip().upper()
    gw = get_adapter("payment")
    res = log_call("payment", "verify_bank_account", gw.name, lambda: gw.verify_bank_account(acct, ifsc, data["holder_name"]))
    if not res.ok:
        raise ValidationError(f"Bank verification failed: {res.message}")
    for b in BankAccount.query.filter_by(owner_type=owner_type, owner_id=owner_id, is_primary=True):
        b.is_primary = False
    ba = BankAccount(owner_type=owner_type, owner_id=owner_id, holder_name=data["holder_name"],
                     account_no_enc=encrypt_field(acct), account_masked=mask_value(acct, 4), ifsc=ifsc,
                     bank_name=res.raw.get("bank"), branch=res.raw.get("branch"), upi_vpa=data.get("upi_vpa"),
                     is_primary=True, verified=True, verification_ref=res.reference, verified_name=res.raw.get("name"),
                     verified_at=utcnow())
    db.session.add(ba)
    db.session.flush()
    audit_service.log("bank_account_added", "RECORD", ba, remarks=f"{owner_type}#{owner_id} {ba.account_masked} penny-drop OK")
    return ba


def bank_accounts(owner_type, owner_id):
    return BankAccount.query.filter_by(owner_type=owner_type, owner_id=owner_id).order_by(BankAccount.id.desc()).all()


# ===================================================================== buyer
BUYER_FIELDS = ["buyer_type", "entity_type", "business_name", "contact_name", "mobile", "email", "address", "district",
                "state", "pincode", "lat", "lng", "licence_no", "licence_valid_from", "licence_valid_to",
                "licence_category"]


def create_buyer(user, data, apmc_id):
    _require(data, ["buyer_type", "business_name", "contact_name", "mobile", "address", "state"])
    _check_mobile(data.get("mobile"))
    if data["buyer_type"] not in ("INDIVIDUAL", "TRADER", "PROCESSOR", "WHOLESALER", "EXPORTER", "RETAILER"):
        raise ValidationError("Invalid buyer type")
    vf, vt = data.get("licence_valid_from"), data.get("licence_valid_to")
    if vf and vt and vt < vf:
        raise ValidationError("Licence validity end must be after start")
    from app.models.apmc import Apmc

    apmc = db.session.get(Apmc, apmc_id)
    if not apmc:
        raise ValidationError("Select a valid APMC")
    b = Buyer(user_id=getattr(user, "id", None), apmc_id=apmc.id, buyer_code=next_id("buyer", apmc.code),
              status="PENDING", **{k: (data.get(k) if data.get(k) not in ("",) else None) for k in BUYER_FIELDS})
    db.session.add(b)
    db.session.flush()
    audit_service.log("buyer_registered", "RECORD", b, new=b)
    return b


def update_buyer(b, data, actor):
    _check_mobile(data.get("mobile"))
    old = b.to_dict()
    for k in BUYER_FIELDS:
        if k in data:
            setattr(b, k, data.get(k) if data.get(k) != "" else None)
    audit_service.log("buyer_updated", "RECORD", b, old=old, new=b, changes=audit_service.model_changes(b))
    return b


def _ledger(buyer, etype, amount, ref, actor, note=None):
    db.session.add(BuyerLedgerEntry(buyer_id=buyer.id, entry_type=etype, amount=money(amount), reference=ref,
                                    deposit_balance=buyer.security_deposit, blocked_balance=buyer.blocked_amount,
                                    note=note, created_by_id=getattr(actor, "id", None), created_at=utcnow()))


def record_deposit(buyer, amount, ref, actor):
    amount = money(amount)
    if amount <= 0:
        raise ValidationError("Deposit must be positive")
    if not (actor.can("payment.manage") or actor.can("buyer.manage")):
        raise PermissionDenied("Deposits are recorded by APMC accounts after bank confirmation")
    buyer.security_deposit = money(buyer.security_deposit) + amount
    _ledger(buyer, "DEPOSIT", amount, ref, actor)
    audit_service.log("buyer_deposit", "PAYMENT", buyer, remarks=f"Rs {amount} ref {ref}")
    return buyer


def withdraw_deposit(buyer, amount, ref, actor):
    amount = money(amount)
    free = money(buyer.security_deposit) - money(buyer.blocked_amount)
    if amount <= 0 or amount > free:
        raise ValidationError(f"Withdrawable deposit is Rs {free}")
    buyer.security_deposit = money(buyer.security_deposit) - amount
    _ledger(buyer, "WITHDRAW", amount, ref, actor)
    audit_service.log("buyer_deposit_withdrawn", "PAYMENT", buyer, remarks=f"Rs {amount}")
    return buyer


def set_credit_limit(buyer, amount, actor, note=None):
    if not actor.can("buyer.manage"):
        raise PermissionDenied("Not authorised")
    amount = money(amount)
    if amount < 0:
        raise ValidationError("Invalid credit limit")
    buyer.credit_limit = amount
    _ledger(buyer, "CREDIT_LIMIT", amount, None, actor, note)
    audit_service.log("buyer_credit_limit", "APPROVAL", buyer, remarks=f"Rs {amount} {note or ''}")
    return buyer


def block_amount(buyer, amount, ref, actor):
    buyer.blocked_amount = money(buyer.blocked_amount) + money(amount)
    _ledger(buyer, "BLOCK", amount, ref, actor)


def unblock_amount(buyer, amount, ref, actor):
    buyer.blocked_amount = max(money(0), money(buyer.blocked_amount) - money(amount))
    _ledger(buyer, "UNBLOCK", amount, ref, actor)


def forfeit_deposit(buyer, amount, ref, actor):
    amount = money(amount)
    if amount <= 0:
        return
    buyer.security_deposit = max(money(0), money(buyer.security_deposit) - amount)
    _ledger(buyer, "FORFEIT", amount, ref, actor, "Payment default")
    audit_service.log("buyer_deposit_forfeited", "PAYMENT", buyer, remarks=f"Rs {amount} {ref}")


# ===================================================================== transporter / driver / vehicle
def create_transporter(user, data, apmc_id):
    _require(data, ["name", "contact_name", "mobile", "address"])
    _check_mobile(data.get("mobile"))
    from app.models.apmc import Apmc

    apmc = db.session.get(Apmc, apmc_id)
    t = Transporter(user_id=getattr(user, "id", None), apmc_id=apmc.id, code=next_id("transporter", apmc.code),
                    name=data["name"], contact_name=data["contact_name"], mobile=data["mobile"],
                    email=data.get("email"), address=data["address"], status="PENDING")
    db.session.add(t)
    db.session.flush()
    audit_service.log("transporter_registered", "RECORD", t, new=t)
    return t


def add_driver(t, data, actor):
    _require(data, ["name", "mobile", "dl_number", "dl_valid_to"])
    _check_mobile(data.get("mobile"))
    from app.integrations.kyc.simulated import validate_format

    ok, err = validate_format("DL", data["dl_number"])
    if not ok:
        raise ValidationError(err, details={"dl_number": err})
    if data["dl_valid_to"] < date.today():
        raise ValidationError("Driving licence has expired")
    dl = data["dl_number"].upper().replace(" ", "")
    if Driver.query.filter_by(dl_number=dl).first():
        raise ValidationError("A driver with this licence is already registered")
    d = Driver(transporter_id=t.id, code=next_id("driver", t.apmc.code), name=data["name"], mobile=data["mobile"],
               dob=data.get("dob"), dl_number=dl, dl_class=data.get("dl_class"), dl_valid_to=data["dl_valid_to"],
               status="PENDING", user_id=data.get("user_id"))
    db.session.add(d)
    db.session.flush()
    audit_service.log("driver_added", "RECORD", d)
    return d


def add_vehicle(t, data, actor):
    _require(data, ["reg_no", "vehicle_type", "capacity_kg", "insurance_valid_to", "fitness_valid_to", "permit_valid_to"])
    reg = data["reg_no"].upper().replace(" ", "").replace("-", "")
    if not REG_NO_RE.match(reg):
        raise ValidationError("Invalid vehicle registration number (e.g. MH27AB1234)")
    if Vehicle.query.filter_by(reg_no=reg).first():
        raise ValidationError("Vehicle already registered")
    cap = int(data["capacity_kg"])
    if cap <= 0 or cap > 60000:
        raise ValidationError("Capacity must be 1-60000 kg")
    v = Vehicle(transporter_id=t.id, reg_no=reg, vehicle_type=data["vehicle_type"], capacity_kg=cap,
                rc_valid_to=data.get("rc_valid_to"), insurance_policy_no=data.get("insurance_policy_no"),
                insurance_valid_to=data["insurance_valid_to"], fitness_valid_to=data["fitness_valid_to"],
                permit_type=data.get("permit_type"), permit_valid_to=data["permit_valid_to"],
                puc_valid_to=data.get("puc_valid_to"), gps_device_id=data.get("gps_device_id"), status="PENDING")
    db.session.add(v)
    db.session.flush()
    audit_service.log("vehicle_added", "RECORD", v)
    return v


def update_vehicle_documents(v, data, actor):
    for f in ("insurance_valid_to", "fitness_valid_to", "permit_valid_to", "rc_valid_to", "puc_valid_to",
              "insurance_policy_no", "gps_device_id"):
        if data.get(f):
            setattr(v, f, data[f])
    audit_service.log("vehicle_documents_updated", "RECORD", v)
    return v


def set_availability(entity, available):
    entity.available = bool(available)
    return entity

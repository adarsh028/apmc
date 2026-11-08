"""KYC provider adapter. Simulated UIDAI / NSDL / GSTN / Parivahan / ECI / DigiLocker.

Validation is real (formats, Verhoeff checksum, GSTIN check digit); the registry lookup
is a local table (KycRegistryRecord) standing in for the government databases.
"""
import re
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, timedelta

# ---------------------------------------------------------------- Verhoeff (Aadhaar)
_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
    [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
    [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
    [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_valid(num: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(num)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def verhoeff_digit(num: str) -> str:
    c = 0
    for i, ch in enumerate(reversed(num)):
        c = _D[c][_P[(i + 1) % 8][int(ch)]]
    return str(_INV[c])


# ---------------------------------------------------------------- GSTIN check digit
_GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_check_char(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        v = _GST_CHARS.index(ch) * (2 if i % 2 else 1)
        total += v // 36 + v % 36
    return _GST_CHARS[(36 - total % 36) % 36]


PATTERNS = {
    "AADHAAR": re.compile(r"^[2-9]\d{11}$"),
    "PAN": re.compile(r"^[A-Z]{3}[ABCFGHLJPT][A-Z]\d{4}[A-Z]$"),
    "GSTIN": re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$"),
    "DL": re.compile(r"^[A-Z]{2}\d{2}\s?\d{4}\d{7}$"),
    "VOTER": re.compile(r"^[A-Z]{3}\d{7}$"),
    "FARMER_ID": re.compile(r"^[A-Z]{2}\d{10,12}$"),
    "RC": re.compile(r"^[A-Z]{2}\d{1,2}[A-Z]{0,3}\d{4}$"),
}


def normalize(id_type: str, value: str) -> str:
    v = (value or "").upper().replace(" ", "").replace("-", "")
    return v


def validate_format(id_type: str, value: str) -> tuple[bool, str | None]:
    v = normalize(id_type, value)
    pat = PATTERNS.get(id_type)
    if pat is None:
        return False, f"Unsupported ID type {id_type}"
    if not pat.match(v):
        return False, f"Invalid {id_type} format"
    if id_type == "AADHAAR" and not verhoeff_valid(v):
        return False, "Aadhaar checksum (Verhoeff) failed"
    if id_type == "GSTIN" and gstin_check_char(v[:14]) != v[14]:
        return False, "GSTIN check digit invalid"
    return True, None


def name_similarity(a: str, b: str) -> int:
    """Token-overlap similarity 0..100 used for name-match on registry records."""
    ta = {t for t in re.split(r"\W+", (a or "").lower()) if t}
    tb = {t for t in re.split(r"\W+", (b or "").lower()) if t}
    if not ta or not tb:
        return 0
    return int(100 * len(ta & tb) / len(ta | tb))


@dataclass
class KycResult:
    status: str  # VERIFIED | REJECTED | PENDING
    reference: str | None = None
    name_on_record: str | None = None
    name_match: int | None = None
    valid_to: date | None = None
    message: str | None = None
    raw: dict = field(default_factory=dict)


class KycProvider(ABC):
    name = "base"

    @abstractmethod
    def verify(self, id_type: str, value: str, token: str, claimed_name: str, method: str = "ONLINE") -> KycResult: ...


class SimulatedKycProvider(KycProvider):
    name = "simulated"
    PROVIDERS = {"AADHAAR": "UIDAI (sim)", "PAN": "NSDL (sim)", "GSTIN": "GSTN (sim)", "DL": "Parivahan Sarathi (sim)",
                 "RC": "Parivahan Vahan (sim)", "VOTER": "ECI (sim)", "FARMER_ID": "AgriStack Farmer Registry (sim)"}

    def verify(self, id_type, value, token, claimed_name, method="ONLINE"):
        from app.models.kyc import KycRegistryRecord

        ok, err = validate_format(id_type, value)
        ref = f"{id_type[:3]}-{uuid.uuid4().hex[:10].upper()}"
        if not ok:
            return KycResult("REJECTED", reference=ref, message=err)
        rec = KycRegistryRecord.query.filter_by(id_type=id_type, token=token).first()
        if rec:
            if rec.status != "ACTIVE":
                return KycResult("REJECTED", reference=ref, message=f"Record status at registry: {rec.status}")
            score = name_similarity(rec.name, claimed_name)
            if score < 50:
                return KycResult("REJECTED", reference=ref, name_on_record=rec.name, name_match=score,
                                 message="Name does not match registry record")
            if rec.valid_to and rec.valid_to < date.today():
                return KycResult("REJECTED", reference=ref, name_on_record=rec.name, name_match=score,
                                 valid_to=rec.valid_to, message="Document expired as per registry")
            return KycResult("VERIFIED", reference=ref, name_on_record=rec.name, name_match=score,
                             valid_to=rec.valid_to, message="Matched registry record")
        # Not in the simulated registry: a structurally valid ID is accepted (as a live API would for
        # a real number) and the claimed name echoed back. Validity of PAN/Aadhaar is open-ended.
        valid_to = None
        if id_type in ("DL", "RC"):
            valid_to = date.today() + timedelta(days=365 * 5)
        return KycResult("VERIFIED", reference=ref, name_on_record=(claimed_name or "").upper(), name_match=100,
                         valid_to=valid_to, message=f"Verified via {self.PROVIDERS.get(id_type)}",
                         raw={"method": method})

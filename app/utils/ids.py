"""Human-readable sequential identifiers, e.g. FRM-AMT001-000123."""
from datetime import datetime

from app.extensions import db

PREFIXES = {
    "farmer": "FRM",
    "buyer": "BYR",
    "transporter": "TRN",
    "driver": "DRV",
    "lot": "LOT",
    "inspection": "QIR",
    "seal": "SEAL",
    "auction": "AUC",
    "sale": "SO",
    "invoice": "INV",
    "payment": "PAY",
    "settlement": "STL",
    "shipment": "SHP",
    "gatepass": "GP",
    "pod": "POD",
    "alert": "FAL",
    "grievance": "GRV",
    "compliance": "CMP",
    "notice": "SCN",
    "document": "DOC",
    "report": "RPT",
    "refund": "RFD",
    "lab": "LAB",
    "weighbridge": "WB",
    "apmc_reg": "APMCREG",
    "licence": "LIC",
    # Yard Trade
    "agent": "CA",
    "inward": "IGP",
    "outward": "OGP",
    "yardlot": "YLT",
    "yardauction": "YAU",
    "yardsale": "YSL",
    "weighslip": "WSL",
    "tdispatch": "TDS",
    "freturn": "FRT",
    "bpayment": "BPY",
    "fsettlement": "FST",
    "stockadj": "ADJ",
}


def next_id(kind: str, scope: str | None = None, width: int = 6) -> str:
    """Allocate the next id for `kind` atomically using the IdSequence table."""
    from app.models.admin import IdSequence

    prefix = PREFIXES.get(kind, kind.upper())
    key = f"{kind}:{scope or ''}"
    seq = db.session.get(IdSequence, key, with_for_update=True)
    if seq is None:
        seq = IdSequence(key=key, value=0)
        db.session.add(seq)
    seq.value += 1
    db.session.flush()
    parts = [prefix]
    if scope:
        parts.append(scope)
    parts.append(str(seq.value).zfill(width))
    return "-".join(parts)


def year_scope(apmc_code: str | None = None) -> str:
    y = datetime.utcnow().strftime("%Y")
    return f"{apmc_code}-{y}" if apmc_code else y

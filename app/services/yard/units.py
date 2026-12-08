"""Weight units. The yard works in quintals: 1 quintal = 100 kg."""
from decimal import Decimal

from app.services.errors import ValidationError
from app.utils.helpers import qty

KG_PER_QUINTAL = Decimal("100")
KG_PER_UNIT = {"QTL": Decimal("100"), "KG": Decimal("1"), "MT": Decimal("1000")}


def to_qtl(value, unit="QTL") -> Decimal:
    """Convert a quantity in QTL / KG / MT to quintals (3 decimals)."""
    unit = (unit or "QTL").upper()
    if unit not in KG_PER_UNIT:
        raise ValidationError(f"Unknown unit '{unit}'", details={"unit": "invalid"})
    return qty(Decimal(str(value)) * KG_PER_UNIT[unit] / KG_PER_QUINTAL)


def kg_to_qtl(kg) -> Decimal:
    return qty(Decimal(str(kg)) / KG_PER_QUINTAL)

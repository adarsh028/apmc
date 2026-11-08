"""Market fee & statutory charge calculation with historical rate snapshots."""
from datetime import date
from decimal import Decimal

from sqlalchemy import or_

from app.models.apmc import FeeConfig
from app.services.errors import ValidationError
from app.utils.helpers import money


def get_config(apmc_id, commodity_id, on=None):
    on = on or date.today()
    base = FeeConfig.query.filter(
        FeeConfig.apmc_id == apmc_id, FeeConfig.active.is_(True), FeeConfig.effective_from <= on,
        or_(FeeConfig.effective_to.is_(None), FeeConfig.effective_to >= on))
    cfg = base.filter(FeeConfig.commodity_id == commodity_id).order_by(FeeConfig.effective_from.desc()).first()
    if cfg is None:
        cfg = base.filter(FeeConfig.commodity_id.is_(None)).order_by(FeeConfig.effective_from.desc()).first()
    return cfg


def snapshot(cfg):
    return {
        "fee_config_id": cfg.id,
        "market_fee_pct": str(cfg.market_fee_pct),
        "supervision_cess_pct": str(cfg.supervision_cess_pct),
        "farmer_deduction_pct": str(cfg.farmer_deduction_pct),
        "handling_per_unit": str(cfg.handling_per_unit),
        "weighing_per_unit": str(cfg.weighing_per_unit),
        "transport_rate_per_km_unit": str(cfg.transport_rate_per_km_unit),
        "gst_pct_on_fee": str(cfg.gst_pct_on_fee),
        "effective_from": cfg.effective_from.isoformat(),
    }


def compute(quantity, unit_price, snap: dict, distance_km=0.0):
    """Pure calculation from a snapshot. Market fee + cess (+GST on fee) + transport are paid by the buyer
    on top of the gross; handling/weighing/other deductions are deducted from the farmer's gross."""
    q = Decimal(str(quantity))
    p = Decimal(str(unit_price))
    gross = money(q * p)
    pct = lambda k: Decimal(snap.get(k) or "0") / Decimal(100)  # noqa: E731
    market_fee = money(gross * pct("market_fee_pct"))
    cess = money(gross * pct("supervision_cess_pct"))
    gst = money((market_fee + cess) * pct("gst_pct_on_fee"))
    transport = money(q * Decimal(snap.get("transport_rate_per_km_unit") or "0") * Decimal(str(distance_km or 0)))
    handling = money(q * Decimal(snap.get("handling_per_unit") or "0"))
    weighing = money(q * Decimal(snap.get("weighing_per_unit") or "0"))
    other = money(gross * pct("farmer_deduction_pct"))
    buyer_payable = gross + market_fee + cess + gst + transport
    farmer_net = gross - handling - weighing - other
    if farmer_net < 0:
        raise ValidationError("Deductions exceed the gross sale amount")
    return {
        "gross_amount": gross, "market_fee": market_fee, "statutory_charges": cess, "gst_on_fee": gst,
        "transport_charges": transport, "buyer_payable": money(buyer_payable),
        "handling_charges": handling, "weighing_charges": weighing, "other_deductions": other,
        "farmer_net": money(farmer_net),
        "apmc_revenue": money(market_fee + cess + gst),
    }

"""Anomaly scoring model adapter.

`RuleBasedAnomalyModel` is a versioned, explainable scorer combining deterministic rules with
statistical tests (z-score / IQR). A trained ML model would implement the same `score_*` API
and set a different MODEL_VERSION; every FraudAlert records which version produced it.
"""
import statistics
from dataclasses import dataclass, field


@dataclass
class Score:
    risk: int  # 0..100
    flagged: bool
    reasons: list = field(default_factory=list)
    method: str = "RULE"
    features: dict = field(default_factory=dict)


def _clamp(x):
    return max(0, min(100, int(round(x))))


class RuleBasedAnomalyModel:
    MODEL_VERSION = "rules-stat-v1.2"
    name = "rules"

    # ---------------------------------------------------------- prices / bids
    def score_price(self, price: float, history: list[float]) -> Score:
        """Unusual price vs. recent accepted prices for the same commodity (z-score + IQR)."""
        if len(history) < 5:
            return Score(0, False, ["insufficient history"], "STATISTICAL")
        mean = statistics.fmean(history)
        sd = statistics.pstdev(history) or (mean * 0.05) or 1.0
        z = (price - mean) / sd
        q = statistics.quantiles(history, n=4)
        iqr = q[2] - q[0]
        lo, hi = q[0] - 1.5 * iqr, q[2] + 1.5 * iqr
        outside = price < lo or price > hi
        risk = _clamp(abs(z) * 22 + (20 if outside else 0))
        flagged = abs(z) >= 3 or (outside and abs(z) >= 2)
        return Score(risk, flagged, [f"z-score {z:.2f} vs mean {mean:.2f}", f"IQR bounds [{lo:.2f}, {hi:.2f}]"],
                     "STATISTICAL", {"z": round(z, 3), "mean": round(mean, 2), "iqr_lo": lo, "iqr_hi": hi})

    def score_bid_jump(self, new_amount: float, current: float, opening: float) -> Score:
        base = max(current, opening, 1)
        jump = (new_amount - base) / base
        if jump >= 0.5:
            return Score(_clamp(50 + jump * 40), True, [f"bid jump {jump:.0%} over current price"], "RULE",
                         {"jump": round(jump, 3)})
        return Score(_clamp(jump * 60), False)

    def score_shill_pattern(self, buyer_shared_ip_with_farmer: bool, buyer_win_rate: float, bids_never_win: int) -> Score:
        reasons, risk = [], 0
        if buyer_shared_ip_with_farmer:
            risk += 60
            reasons.append("bidder shares network address with the selling farmer")
        if bids_never_win >= 10 and buyer_win_rate < 0.05:
            risk += 30
            reasons.append(f"{bids_never_win} bids placed with {buyer_win_rate:.0%} win rate (price inflation pattern)")
        return Score(_clamp(risk), risk >= 50, reasons, "RULE")

    def score_sniping(self, seconds_before_end: float, buyer_recent_snipes: int) -> Score:
        if seconds_before_end <= 5 and buyer_recent_snipes >= 3:
            return Score(55, True, [f"{buyer_recent_snipes} last-second bids in recent auctions"], "RULE")
        return Score(0, False)

    # ---------------------------------------------------------- seals
    def score_duplicate_scan(self, km_apart: float, minutes_apart: float, max_km: float, window_min: float) -> Score:
        if minutes_apart <= 0:
            minutes_apart = 0.1
        speed = km_apart / (minutes_apart / 60)
        if km_apart >= max_km and minutes_apart <= window_min:
            return Score(_clamp(70 + min(30, speed / 20)), True,
                         [f"same seal scanned {km_apart:.1f} km apart within {minutes_apart:.0f} min "
                          f"(implied {speed:.0f} km/h)"], "RULE", {"km": km_apart, "minutes": minutes_apart})
        if speed > 150 and km_apart > 5:
            return Score(60, True, [f"implausible movement speed {speed:.0f} km/h between scans"], "RULE")
        return Score(0, False)

    def score_hash_mismatch(self) -> Score:
        return Score(90, True, ["presented seal hash does not match registered digital seal (possible counterfeit)"])

    # ---------------------------------------------------------- logistics
    def score_route(self, deviation_km: float, threshold_km: float, consecutive: int) -> Score:
        if deviation_km <= threshold_km:
            return Score(0, False)
        risk = 40 + min(40, (deviation_km - threshold_km) * 3) + min(20, consecutive * 5)
        return Score(_clamp(risk), True, [f"vehicle {deviation_km:.1f} km off planned corridor "
                                          f"(threshold {threshold_km} km), {consecutive} consecutive points"])

    def score_quantity_mismatch(self, sealed: float, delivered: float, tolerance_pct: float) -> Score:
        if sealed <= 0:
            return Score(0, False)
        diff = (sealed - delivered) / sealed * 100
        if abs(diff) <= tolerance_pct:
            return Score(0, False)
        return Score(_clamp(40 + abs(diff) * 4), True,
                     [f"delivered quantity differs from sealed quantity by {diff:.2f}% (tolerance {tolerance_pct}%)"])

    # ---------------------------------------------------------- payments / access
    def score_payment(self, paid: float, due: float, failed_attempts: int) -> Score:
        reasons, risk = [], 0
        if abs(paid - due) > 0.01:
            risk += 70
            reasons.append(f"amount paid {paid:.2f} differs from amount due {due:.2f}")
        if failed_attempts >= 3:
            risk += 25
            reasons.append(f"{failed_attempts} failed payment attempts")
        return Score(_clamp(risk), risk >= 50, reasons)

    def score_multi_login(self, distinct_users_same_ip: int, distinct_ips_user_1h: int) -> Score:
        reasons, risk = [], 0
        if distinct_users_same_ip >= 3:
            risk += 20 * distinct_users_same_ip
            reasons.append(f"{distinct_users_same_ip} different accounts from one address in 24h")
        if distinct_ips_user_1h >= 4:
            risk += 15 * distinct_ips_user_1h
            reasons.append(f"account used from {distinct_ips_user_1h} addresses in 1h")
        return Score(_clamp(risk), risk >= 50, reasons)

    def score_unauthorized_change(self, audit_chain_ok: bool, ledger_ok: bool) -> Score:
        if audit_chain_ok and ledger_ok:
            return Score(0, False)
        reasons = []
        if not audit_chain_ok:
            reasons.append("audit log hash chain broken")
        if not ledger_ok:
            reasons.append("ledger verification failed")
        return Score(100, True, reasons)

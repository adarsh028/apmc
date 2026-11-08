"""Simulated payment gateway with signed webhooks, escrow, payouts, refunds and penny-drop."""
import json
import random
import re
import uuid

from flask import current_app

from app.integrations.payment.base import GatewayResult, PaymentGateway
from app.utils.crypto import hmac_sign, hmac_verify
from app.utils.helpers import utcnow

IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
BANKS = {"SBIN": "State Bank of India", "HDFC": "HDFC Bank", "ICIC": "ICICI Bank", "UBIN": "Union Bank of India",
         "BKID": "Bank of India", "MAHB": "Bank of Maharashtra", "PUNB": "Punjab National Bank",
         "UTIB": "Axis Bank", "CNRB": "Canara Bank", "BARB": "Bank of Baroda"}


class SimulatedPaymentGateway(PaymentGateway):
    name = "simulated"

    # In-process store for status queries (reconciliation reads persisted events instead in prod).
    _orders: dict = {}

    def _secret(self):
        return current_app.config["PAYMENT_WEBHOOK_SECRET"]

    def _utr(self, prefix="SIMU"):
        return prefix + uuid.uuid4().hex[:12].upper()

    def create_order(self, txn_no, amount, method, payer):
        if float(amount) <= 0:
            return GatewayResult(False, status="FAILED", message="Amount must be positive")
        if method == "RTGS" and float(amount) < 200000:
            return GatewayResult(False, status="FAILED", message="RTGS minimum is Rs 2,00,000")
        if method == "UPI" and float(amount) > 500000:
            return GatewayResult(False, status="FAILED", message="UPI limit exceeded (max Rs 5,00,000); use NEFT/RTGS")
        gid = "order_" + uuid.uuid4().hex[:16]
        self._orders[gid] = {"txn_no": txn_no, "amount": float(amount), "status": "PENDING", "method": method}
        instructions = {
            "UPI": {"collect_vpa": "apmc.escrow@simbank", "note": txn_no},
            "NEFT": {"beneficiary": "APMC ESCROW A/C", "account": "9999" + txn_no[-8:].replace("-", "0"),
                     "ifsc": "SIMB0000001"},
            "RTGS": {"beneficiary": "APMC ESCROW A/C", "account": "8888" + txn_no[-8:].replace("-", "0"),
                     "ifsc": "SIMB0000001"},
        }.get(method, {})
        return GatewayResult(True, reference=gid, status="PENDING", raw={"instructions": instructions})

    def should_fail(self) -> bool:
        rate = float(current_app.config.get("PAYMENT_SIM_FAILURE_RATE") or 0)
        return random.random() < rate

    def build_webhook(self, gateway_order_id, txn_no, amount, succeed, reason=None):
        payload = {
            "event": "payment.captured" if succeed else "payment.failed",
            "gateway_order_id": gateway_order_id,
            "txn_no": txn_no,
            "amount": float(amount),
            "utr": self._utr() if succeed else None,
            "reason": None if succeed else (reason or "Payment declined by remitter bank"),
            "ts": utcnow().isoformat(),
        }
        if gateway_order_id in self._orders:
            self._orders[gateway_order_id]["status"] = "SUCCESS" if succeed else "FAILED"
            self._orders[gateway_order_id]["utr"] = payload["utr"]
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return payload, hmac_sign(self._secret(), body)

    def verify_webhook(self, payload, signature):
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hmac_verify(self._secret(), body, signature)

    def hold_in_escrow(self, gateway_ref, amount):
        return GatewayResult(True, reference="ESC" + uuid.uuid4().hex[:10].upper(), status="HELD")

    def release_escrow(self, gateway_ref, amount):
        return GatewayResult(True, reference="REL" + uuid.uuid4().hex[:10].upper(), status="RELEASED")

    def payout(self, beneficiary, amount, narration):
        if not beneficiary.get("account_no") or not beneficiary.get("ifsc"):
            return GatewayResult(False, status="FAILED", message="Beneficiary bank account missing")
        if not IFSC_RE.match(beneficiary["ifsc"]):
            return GatewayResult(False, status="FAILED", message="Invalid IFSC")
        return GatewayResult(True, reference=self._utr("PAYO"), status="SUCCESS",
                             raw={"narration": narration, "amount": float(amount)})

    def refund(self, gateway_ref, amount, reason):
        return GatewayResult(True, reference=self._utr("RFND"), status="SUCCESS")

    def fetch_status(self, gateway_order_id):
        o = self._orders.get(gateway_order_id)
        if not o:
            return GatewayResult(True, reference=gateway_order_id, status="UNKNOWN")
        return GatewayResult(True, reference=o.get("utr"), status=o["status"], raw=o)

    def verify_bank_account(self, account_no, ifsc, holder_name):
        ifsc = (ifsc or "").upper()
        if not IFSC_RE.match(ifsc):
            return GatewayResult(False, status="FAILED", message="Invalid IFSC code format")
        if not re.fullmatch(r"\d{9,18}", account_no or ""):
            return GatewayResult(False, status="FAILED", message="Account number must be 9-18 digits")
        bank = BANKS.get(ifsc[:4], "Simulated Bank")
        return GatewayResult(True, reference="PD" + uuid.uuid4().hex[:10].upper(), status="SUCCESS",
                             raw={"name": (holder_name or "").upper(), "bank": bank, "branch": f"Branch {ifsc[-6:]}"})

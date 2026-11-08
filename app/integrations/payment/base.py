"""Payment gateway adapter interface (UPI / NEFT / RTGS / escrow / payouts / refunds)."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class GatewayResult:
    ok: bool
    reference: str | None = None
    status: str | None = None  # PENDING | SUCCESS | FAILED
    message: str | None = None
    raw: dict = field(default_factory=dict)


class PaymentGateway(ABC):
    name = "base"

    @abstractmethod
    def create_order(self, txn_no: str, amount, method: str, payer: dict) -> GatewayResult:
        """Create a collect request / virtual account. Returns gateway order id in `reference`."""

    @abstractmethod
    def build_webhook(self, gateway_order_id: str, txn_no: str, amount, succeed: bool, reason: str | None = None) -> tuple[dict, str]:
        """(payload, signature) for a callback - used by the simulator to deliver webhooks."""

    @abstractmethod
    def verify_webhook(self, payload: dict, signature: str) -> bool:
        """Verify the authenticity of a gateway callback."""

    @abstractmethod
    def hold_in_escrow(self, gateway_ref: str, amount) -> GatewayResult: ...

    @abstractmethod
    def release_escrow(self, gateway_ref: str, amount) -> GatewayResult: ...

    @abstractmethod
    def payout(self, beneficiary: dict, amount, narration: str) -> GatewayResult:
        """Transfer to a beneficiary bank account (farmer, APMC, transporter)."""

    @abstractmethod
    def refund(self, gateway_ref: str, amount, reason: str) -> GatewayResult: ...

    @abstractmethod
    def fetch_status(self, gateway_order_id: str) -> GatewayResult:
        """Used for reconciliation."""

    @abstractmethod
    def verify_bank_account(self, account_no: str, ifsc: str, holder_name: str) -> GatewayResult:
        """Penny-drop verification. raw['name'] carries the name registered with the bank."""

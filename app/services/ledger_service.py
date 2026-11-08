"""Module 18 - Blockchain & tamper-evident audit (service facade over the ledger adapter)."""
from app.integrations import get_adapter, log_call
from app.models.governance import LedgerEntry
from app.utils.crypto import hash_obj

ANCHORED_EVENTS = {
    "SEAL_GENERATED", "SEAL_VERIFIED", "SEAL_ACTIVATED", "SEAL_LISTED", "SEAL_AUCTIONED", "SEAL_SOLD",
    "SEAL_PAYMENT_AUTHORIZED", "SEAL_DISPATCHED", "SEAL_IN_TRANSIT", "SEAL_DELIVERED", "SEAL_COMPLETED",
    "SEAL_SUSPENDED", "SEAL_REVOKED", "SEAL_REINSTATED", "AUCTION_RESULT", "PAYMENT_CONFIRMED", "DISPATCH",
    "DELIVERY_PROOF", "SETTLEMENT", "INSPECTION_APPROVED", "CONTRACT_SIGNED", "REPORT_APPROVED",
}


def anchor(event_type: str, entity_type: str, entity_ref: str, payload: dict) -> LedgerEntry:
    """Anchor the SHA-256 of `payload` on the ledger. The payload itself is never stored on-chain,
    so personal data must not leak - callers pass identifiers and hashes only."""
    adapter = get_adapter("blockchain")
    payload_hash = hash_obj(payload)
    return log_call("blockchain", "anchor", adapter.name,
                    lambda: adapter.anchor(event_type, entity_type, entity_ref, payload_hash), entity_ref)


def verify_payload(entry: LedgerEntry, payload: dict) -> bool:
    return entry.payload_hash == hash_obj(payload)


def verify_chain() -> dict:
    return get_adapter("blockchain").verify()


def seal_pending_block():
    return get_adapter("blockchain").seal_block(force=True)


def entries_for(entity_ref: str):
    return LedgerEntry.query.filter_by(entity_ref=entity_ref).order_by(LedgerEntry.seq).all()

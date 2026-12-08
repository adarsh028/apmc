"""Independent status machines (spec section 15). The lifecycle is NOT one status field: each concern has its own
machine and the overall picture is derived from the underlying transactions and quantities."""
from app.services.errors import LifecycleError

MACHINES = {
    "inward": {
        "REGISTERED": {"ALLOCATED", "RECEIVED", "CANCELLED"},
        "ALLOCATED": {"REGISTERED", "RECEIVED", "CANCELLED"},
        "RECEIVED": set(),
        "CANCELLED": set(),
    },
    "auction": {
        "DRAFT": {"OPEN", "CANCELLED"},
        "OPEN": {"PARTIALLY_SOLD", "COMPLETED", "CANCELLED"},
        "PARTIALLY_SOLD": {"OPEN", "COMPLETED", "CANCELLED"},
        "COMPLETED": set(),
        "CANCELLED": set(),
    },
    "weighment": {
        "PENDING": {"PARTIAL", "COMPLETED", "ADJUSTMENT_PENDING"},
        "PARTIAL": {"PARTIAL", "COMPLETED", "ADJUSTMENT_PENDING"},
        "ADJUSTMENT_PENDING": {"PARTIAL", "COMPLETED"},
        "COMPLETED": {"ADJUSTMENT_PENDING"},
    },
    "dispatch": {
        "PENDING": {"PARTIAL", "FULL"},
        "PARTIAL": {"PARTIAL", "FULL"},
        "FULL": set(),
    },
    "buyer_payment": {
        "PENDING": {"PARTIAL", "PAID", "OVERDUE"},
        "PARTIAL": {"PARTIAL", "PAID", "OVERDUE", "PENDING", "REVERSED"},
        "OVERDUE": {"PARTIAL", "PAID", "PENDING"},
        "PAID": {"PARTIAL", "PENDING", "REVERSED"},
        "REVERSED": {"PENDING", "PARTIAL"},
    },
    "farmer_settlement": {
        "PENDING": {"PARTIAL", "SETTLED"},
        "PARTIAL": {"PARTIAL", "SETTLED", "PENDING", "REVERSED"},
        "SETTLED": {"PARTIAL", "PENDING", "REVERSED"},
        "REVERSED": {"PENDING", "PARTIAL"},
    },
}


def can_transition(machine: str, current: str, target: str) -> bool:
    return current == target or target in MACHINES[machine].get(current, set())


def assert_transition(machine: str, current: str, target: str) -> None:
    if current == target:
        return
    if target not in MACHINES[machine].get(current, set()):
        raise LifecycleError(f"Invalid {machine} status change {current} -> {target}")

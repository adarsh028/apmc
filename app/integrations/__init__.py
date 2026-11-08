"""Integration adapter registry.

Every external dependency (bank/payment gateway, SMS/email/push, UIDAI/DigiLocker KYC,
blockchain network, ML model, GPS, RFID/NFC, weighbridge) is reached only through an adapter
with a stable interface. Only simulated adapters ship; a real provider is added by registering
a class under a new name and changing the *_PROVIDER config value - business code is untouched.
"""
import time
from importlib import import_module

from flask import current_app

REGISTRY = {
    "payment": {"simulated": "app.integrations.payment.simulated:SimulatedPaymentGateway"},
    "sms": {"simulated": "app.integrations.messaging.simulated:SimulatedSms"},
    "email": {"simulated": "app.integrations.messaging.simulated:SimulatedEmail"},
    "push": {"simulated": "app.integrations.messaging.simulated:SimulatedPush"},
    "kyc": {"simulated": "app.integrations.kyc.simulated:SimulatedKycProvider"},
    "blockchain": {"simulated": "app.integrations.blockchain.simulated:PermissionedLedger"},
    "anomaly": {"rules": "app.integrations.anomaly.rules:RuleBasedAnomalyModel"},
}

CONFIG_KEYS = {
    "payment": "PAYMENT_PROVIDER",
    "sms": "SMS_PROVIDER",
    "email": "EMAIL_PROVIDER",
    "push": "PUSH_PROVIDER",
    "kyc": "KYC_PROVIDER",
    "blockchain": "BLOCKCHAIN_PROVIDER",
    "anomaly": "ANOMALY_PROVIDER",
}


def get_adapter(kind: str):
    name = current_app.config.get(CONFIG_KEYS[kind]) or next(iter(REGISTRY[kind]))
    path = REGISTRY[kind].get(name)
    if path is None:
        raise RuntimeError(f"No adapter '{name}' registered for integration '{kind}'")
    mod, cls = path.split(":")
    return getattr(import_module(mod), cls)()


def log_call(integration, operation, provider, fn, request_ref=None):
    """Execute fn() and record an IntegrationLog row for health monitoring."""
    from app.extensions import db
    from app.models.admin import IntegrationLog

    start = time.perf_counter()
    ok, err = True, None
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        ok, err = False, str(exc)[:255]
        raise
    finally:
        db.session.add(IntegrationLog(integration=integration, operation=operation, provider=provider,
                                      success=ok, latency_ms=int((time.perf_counter() - start) * 1000),
                                      request_ref=request_ref, error=err))

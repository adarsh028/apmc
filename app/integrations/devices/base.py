"""Field-device adapters: weighbridge and RFID/NFC readers.

Devices authenticate with an API key and sign their readings with an HMAC over the payload
(using the device's shared secret = API key secret). The simulator page in the UI produces
exactly the payload a device would send.
"""
from app.utils.crypto import hmac_sign, hmac_verify


def device_payload(device_id: str, gross_kg, tare_kg, captured_at_iso: str, vehicle: str = "") -> str:
    return f"{device_id}|{float(gross_kg):.2f}|{float(tare_kg):.2f}|{captured_at_iso}|{vehicle}"


def sign_reading(secret: str, payload: str) -> str:
    return hmac_sign(secret, payload)


def verify_reading(secret: str, payload: str, signature: str) -> bool:
    return hmac_verify(secret, payload, signature)


def normalize_tag(tag_id: str) -> str:
    """RFID/NFC tag serials arrive as hex with separators; normalise to upper hex."""
    return "".join(c for c in (tag_id or "").upper() if c in "0123456789ABCDEF")

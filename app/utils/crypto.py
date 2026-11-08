"""Cryptographic helpers: field encryption, UID tokenisation, hashing, Ed25519 signing."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from flask import current_app

_cache = {}


def _instance_path() -> Path:
    p = Path(current_app.instance_path)
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---------------------------------------------------------------- hashing
def sha256_hex(data) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def canonical_json(obj) -> str:
    """Deterministic JSON used for hashing/signing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def hash_obj(obj) -> str:
    return sha256_hex(canonical_json(obj))


# ---------------------------------------------------------------- field encryption
def _fernet() -> Fernet:
    key = current_app.config.get("FIELD_ENCRYPTION_KEY")
    if not key:
        key_file = _instance_path() / "field_encryption.key"
        if not key_file.exists():
            key_file.write_bytes(Fernet.generate_key())
        key = key_file.read_bytes().decode()
    cache_key = ("fernet", key)
    if cache_key not in _cache:
        _cache[cache_key] = Fernet(key.encode() if isinstance(key, str) else key)
    return _cache[cache_key]


def encrypt_field(value: str | None) -> str | None:
    if value in (None, ""):
        return value
    return _fernet().encrypt(str(value).encode()).decode()


def decrypt_field(token: str | None) -> str | None:
    if not token:
        return token
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return None


# ---------------------------------------------------------------- UID tokenisation
def uid_token(id_type: str, value: str) -> str:
    """Irreversible HMAC token of a government ID. Raw IDs are never stored."""
    secret = current_app.config["UID_TOKEN_SECRET"].encode()
    norm = "".join(ch for ch in str(value).upper() if ch.isalnum())
    return hmac.new(secret, f"{id_type}:{norm}".encode(), hashlib.sha256).hexdigest()


def mask_value(value: str, visible: int = 4, id_type: str | None = None) -> str:
    norm = "".join(ch for ch in str(value) if ch.isalnum()).upper()
    if not norm:
        return ""
    if id_type == "AADHAAR" and len(norm) == 12:
        return f"XXXX-XXXX-{norm[-4:]}"
    if len(norm) <= visible:
        return "X" * len(norm)
    return "X" * (len(norm) - visible) + norm[-visible:]


def hmac_sign(secret: str, payload: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def hmac_verify(secret: str, payload: str, signature: str) -> bool:
    return hmac.compare_digest(hmac_sign(secret, payload), signature or "")


# ---------------------------------------------------------------- Ed25519 signing
def _load_keypair(name: str):
    cache_key = ("ed25519", current_app.instance_path, name)
    if cache_key in _cache:
        return _cache[cache_key]
    key_file = _instance_path() / f"{name}_ed25519.pem"
    if key_file.exists():
        priv = serialization.load_pem_private_key(key_file.read_bytes(), password=None)
    else:
        priv = Ed25519PrivateKey.generate()
        key_file.write_bytes(
            priv.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    pub = priv.public_key()
    pub_raw = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    key_id = f"{name}-" + sha256_hex(pub_raw)[:12]
    _cache[cache_key] = (priv, pub, key_id)
    return _cache[cache_key]


def sign(data: str, key_name: str = "seal") -> tuple[str, str]:
    priv, _pub, key_id = _load_keypair(key_name)
    sig = priv.sign(data.encode("utf-8"))
    return base64.b64encode(sig).decode(), key_id


def verify_signature(data: str, signature_b64: str, key_name: str = "seal") -> bool:
    _priv, pub, _kid = _load_keypair(key_name)
    try:
        pub.verify(base64.b64decode(signature_b64), data.encode("utf-8"))
        return True
    except Exception:  # noqa: BLE001
        return False


def public_key_pem(key_name: str = "seal") -> str:
    _priv, pub, _kid = _load_keypair(key_name)
    return pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def random_otp(digits: int = 6) -> str:
    n = int.from_bytes(os.urandom(4), "big") % (10**digits)
    return str(n).zfill(digits)


def verify_public_key(pub_pem: str, data: str, signature_b64: str) -> bool:
    pub = serialization.load_pem_public_key(pub_pem.encode())
    if not isinstance(pub, Ed25519PublicKey):
        return False
    try:
        pub.verify(base64.b64decode(signature_b64), data.encode())
        return True
    except Exception:  # noqa: BLE001
        return False

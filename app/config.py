"""Application configuration."""
import os
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
INSTANCE_DIR = BASE_DIR / "instance"


def _bool(name, default=False):
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


class Config:
    APP_NAME = "Online APMC Farmer Produce Seal & Transaction System"
    APP_SHORT_NAME = "APMC e-Seal"
    APP_VERSION = "1.0.0"

    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-change-me")
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL") or (
        "sqlite:///" + str(INSTANCE_DIR / "apmc_farmer_seal_transaction.db")
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    UID_TOKEN_SECRET = os.environ.get("UID_TOKEN_SECRET", "dev-uid-token-secret")
    FIELD_ENCRYPTION_KEY = os.environ.get("FIELD_ENCRYPTION_KEY")  # generated into instance/ when empty
    PLATFORM_BASE_URL = os.environ.get("PLATFORM_BASE_URL", "http://127.0.0.1:5000")

    # Sessions & security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)
    REMEMBER_COOKIE_HTTPONLY = True
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)
    WTF_CSRF_TIME_LIMIT = None
    MAX_LOGIN_ATTEMPTS = 5
    LOCKOUT_MINUTES = 15
    PASSWORD_MIN_LENGTH = 8
    OTP_TTL_SECONDS = 300
    RATELIMIT_DEFAULT = "600 per minute"
    RATELIMIT_STORAGE_URI = "memory://"
    RATELIMIT_HEADERS_ENABLED = True

    # Files
    UPLOAD_FOLDER = str(BASE_DIR / "uploads")
    BACKUP_FOLDER = str(BASE_DIR / "backups")
    LOG_FOLDER = str(BASE_DIR / "logs")
    QR_FOLDER = str(BASE_DIR / "app" / "static" / "qr_seals")
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024
    ALLOWED_UPLOAD_EXTENSIONS = {"pdf", "png", "jpg", "jpeg", "webp", "csv", "xlsx", "txt"}

    # i18n
    LANGUAGES = {"en": "English", "hi": "हिन्दी", "mr": "मराठी"}
    BABEL_DEFAULT_LOCALE = "en"
    BABEL_TRANSLATION_DIRECTORIES = str(BASE_DIR / "app" / "translations")

    # Integrations (only simulated adapters ship; real ones plug in by name)
    PAYMENT_PROVIDER = os.environ.get("PAYMENT_PROVIDER", "simulated")
    PAYMENT_WEBHOOK_SECRET = os.environ.get("PAYMENT_WEBHOOK_SECRET", "sim-webhook-secret")
    PAYMENT_SIM_FAILURE_RATE = float(os.environ.get("PAYMENT_SIM_FAILURE_RATE", "0") or 0)
    SMS_PROVIDER = os.environ.get("SMS_PROVIDER", "simulated")
    EMAIL_PROVIDER = os.environ.get("EMAIL_PROVIDER", "simulated")
    PUSH_PROVIDER = os.environ.get("PUSH_PROVIDER", "simulated")
    KYC_PROVIDER = os.environ.get("KYC_PROVIDER", "simulated")
    BLOCKCHAIN_PROVIDER = os.environ.get("BLOCKCHAIN_PROVIDER", "simulated")
    ANOMALY_PROVIDER = os.environ.get("ANOMALY_PROVIDER", "rules")
    LEDGER_BLOCK_SIZE = 10

    # Business defaults (overridable per APMC/commodity via MarketSetting / FeeConfig)
    DEFAULT_MIN_INCREMENT = 10
    DEFAULT_ANTI_SNIPE_SECONDS = 60
    DEFAULT_FARMER_ACCEPT_HOURS = 24
    DEFAULT_QTY_TOLERANCE_PCT = 1.0
    ROUTE_DEVIATION_KM = 10.0
    DUPLICATE_SCAN_KM = 50.0
    DUPLICATE_SCAN_MINUTES = 30
    AVG_TRUCK_SPEED_KMPH = 40.0
    GRIEVANCE_SLA_HOURS = {"HIGH": 48, "MEDIUM": 120, "LOW": 240}

    SCHEDULER_ENABLED = _bool("SCHEDULER_ENABLED", False)
    ITEMS_PER_PAGE = 20


class DevelopmentConfig(Config):
    DEBUG = True


class TestingConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = os.environ.get("TEST_DATABASE_URL", "sqlite://")
    SQLALCHEMY_ENGINE_OPTIONS = {}
    WTF_CSRF_ENABLED = False
    RATELIMIT_ENABLED = False
    SCHEDULER_ENABLED = False
    SECRET_KEY = "test-secret"
    FIELD_ENCRYPTION_KEY = "q2sXqRzMPSrj1kxG0n6f2Yd5sGKCXo2vJfqI5s4oCwY="


class ProductionConfig(Config):
    SESSION_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE = True


CONFIGS = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}

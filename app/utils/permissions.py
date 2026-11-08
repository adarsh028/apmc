"""Roles, permissions and access decorators."""
from functools import wraps

from flask import abort, flash, redirect, request, url_for
from flask_login import current_user


class Role:
    FARMER = "farmer"
    BUYER = "buyer"
    TRANSPORTER = "transporter"
    DRIVER = "driver"
    APMC_OFFICER = "apmc_officer"
    INSPECTOR = "inspector"
    ACCOUNTS = "accounts"
    AUDITOR = "auditor"
    ADMIN = "admin"

    ALL = [FARMER, BUYER, TRANSPORTER, DRIVER, APMC_OFFICER, INSPECTOR, ACCOUNTS, AUDITOR, ADMIN]
    LABELS = {
        FARMER: "Farmer",
        BUYER: "Buyer / Trader",
        TRANSPORTER: "Transporter",
        DRIVER: "Driver",
        APMC_OFFICER: "APMC Officer",
        INSPECTOR: "Quality Inspector",
        ACCOUNTS: "Accounts Officer",
        AUDITOR: "Auditor",
        ADMIN: "System Administrator",
    }
    SELF_REGISTER = [FARMER, BUYER, TRANSPORTER]
    STAFF = [APMC_OFFICER, INSPECTOR, ACCOUNTS, AUDITOR, ADMIN]


# Default permission matrix; persisted to RolePermission and editable by admin.
PERMISSIONS = {
    "farmer.manage": "Approve / suspend farmers",
    "buyer.manage": "Approve / suspend / blacklist buyers",
    "transport.manage": "Approve transporters, drivers, vehicles",
    "kyc.verify": "Review KYC verifications",
    "apmc.configure": "Configure APMC yards, fees, market settings",
    "commodity.manage": "Manage commodity / grade masters",
    "lot.register": "Register produce lots",
    "lot.verify": "Verify produce lots",
    "inspection.perform": "Perform weighment & quality inspection",
    "inspection.approve": "Approve inspection reports",
    "seal.issue": "Generate / activate digital seals",
    "seal.revoke": "Suspend / revoke / reissue seals",
    "seal.scan": "Scan seals",
    "auction.manage": "Create / cancel / reopen auctions",
    "auction.approve": "Approve auction results",
    "auction.bid": "Bid in auctions",
    "sale.manage": "Manage sale orders and amendments",
    "payment.pay": "Pay for purchases",
    "payment.manage": "Reconcile payments, release settlements, refunds",
    "shipment.assign": "Assign transport",
    "shipment.confirm": "Confirm transport assignments",
    "dispatch.authorize": "Authorize dispatch at gate",
    "tracking.update": "Post GPS / checkpoint updates",
    "delivery.confirm": "Confirm delivery / proof of delivery",
    "fraud.review": "Review fraud alerts",
    "ledger.view": "View blockchain ledger",
    "compliance.manage": "Manage compliance rules, checks and notices",
    "grievance.file": "File grievances",
    "grievance.manage": "Investigate / decide grievances",
    "report.view": "View and export reports",
    "report.approve": "Approve reports",
    "document.verify": "Verify documents",
    "audit.view": "View audit trail",
    "admin.system": "System administration",
}

DEFAULT_ROLE_PERMISSIONS = {
    Role.FARMER: ["lot.register", "grievance.file", "payment.pay"],
    Role.BUYER: ["auction.bid", "payment.pay", "grievance.file", "delivery.confirm"],
    Role.TRANSPORTER: ["shipment.confirm", "tracking.update", "grievance.file", "seal.scan"],
    Role.DRIVER: ["tracking.update", "seal.scan"],
    Role.APMC_OFFICER: [
        "farmer.manage", "buyer.manage", "transport.manage", "kyc.verify", "apmc.configure",
        "commodity.manage", "lot.verify", "inspection.approve", "seal.issue", "seal.revoke", "seal.scan",
        "auction.manage", "auction.approve", "sale.manage", "shipment.assign", "dispatch.authorize",
        "fraud.review", "ledger.view", "compliance.manage", "grievance.manage", "report.view",
        "report.approve", "document.verify", "audit.view", "lot.register",
    ],
    Role.INSPECTOR: ["inspection.perform", "seal.issue", "seal.scan", "lot.verify", "document.verify", "report.view"],
    Role.ACCOUNTS: ["payment.manage", "sale.manage", "report.view", "ledger.view"],
    Role.AUDITOR: ["audit.view", "ledger.view", "report.view", "fraud.review", "compliance.manage"],
    Role.ADMIN: list(PERMISSIONS.keys()),
}


def roles_required(*roles):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for("auth.login", next=request.full_path))
            if current_user.role not in roles and current_user.role != Role.ADMIN:
                abort(403)
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def permission_required(*perms):
    """Requires ANY of the listed permissions."""

    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for("auth.login", next=request.full_path))
            if not any(current_user.can(p) for p in perms):
                abort(403)
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def profile_required(fn):
    """For farmer/buyer/transporter: ensure profile exists, else redirect to onboarding."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if current_user.is_authenticated and current_user.role in Role.SELF_REGISTER:
            if current_user.party is None:
                flash("Please complete your profile first.", "warning")
                return redirect(url_for("auth.onboarding"))
        return fn(*args, **kwargs)

    return wrapper

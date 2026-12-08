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
    # Yard Trade roles (physical market-yard lifecycle)
    COMMISSION_AGENT = "commission_agent"
    GATE_OPERATOR = "gate_operator"
    WEIGHMENT_OPERATOR = "weighment_operator"

    ALL = [FARMER, BUYER, TRANSPORTER, DRIVER, APMC_OFFICER, INSPECTOR, ACCOUNTS, AUDITOR, ADMIN,
           COMMISSION_AGENT, GATE_OPERATOR, WEIGHMENT_OPERATOR]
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
        COMMISSION_AGENT: "Commission Agent",
        GATE_OPERATOR: "Gate Operator",
        WEIGHMENT_OPERATOR: "Weighment Operator",
    }
    SELF_REGISTER = [FARMER, BUYER, TRANSPORTER]
    STAFF = [APMC_OFFICER, INSPECTOR, ACCOUNTS, AUDITOR, ADMIN]
    # Yard roles are APMC-bound but deliberately NOT in STAFF: the e-Seal screens keyed on STAFF stay closed to them.
    YARD = [COMMISSION_AGENT, GATE_OPERATOR, WEIGHMENT_OPERATOR]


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
    # ---- Yard Trade
    "yard.view": "View yard trade records (agents and farmers see only their own)",
    "yard.inward": "Register inward gate passes and allocate agents / yard locations",
    "yard.lot": "Manage yard lots (split, transfer custody / location, verify quantity)",
    "yard.auction": "Create and run yard auctions, record sales",
    "yard.bid": "Place bids in yard auctions",
    "yard.weigh": "Record sale weighments",
    "yard.weigh_approve": "Approve weighment differences beyond tolerance",
    "yard.dispatch": "Create transport dispatches and outward gate passes",
    "yard.exit_verify": "Verify vehicles at the exit gate",
    "yard.return": "Process farmer returns of unsold stock",
    "yard.stock_adjust": "Request stock corrections",
    "yard.stock_approve": "Approve stock corrections (maker-checker)",
    "yard.payment": "Record buyer payments and reversals",
    "yard.settle": "Settle farmers",
    "yard.solvency": "Manage solvency, deposits and limits",
    "yard.charges": "Configure the charge master",
    "agent.manage": "Register / approve commission agents and yard locations",
}

YARD_OFFICER_PERMISSIONS = [
    "yard.view", "yard.inward", "yard.lot", "yard.auction", "yard.weigh", "yard.weigh_approve", "yard.dispatch",
    "yard.exit_verify", "yard.return", "yard.stock_adjust", "yard.stock_approve", "yard.solvency", "yard.charges",
    "agent.manage",
]

DEFAULT_ROLE_PERMISSIONS = {
    Role.FARMER: ["lot.register", "grievance.file", "payment.pay", "yard.view"],
    Role.BUYER: ["auction.bid", "payment.pay", "grievance.file", "delivery.confirm", "yard.bid"],
    Role.TRANSPORTER: ["shipment.confirm", "tracking.update", "grievance.file", "seal.scan"],
    Role.DRIVER: ["tracking.update", "seal.scan"],
    Role.APMC_OFFICER: [
        "farmer.manage", "buyer.manage", "transport.manage", "kyc.verify", "apmc.configure",
        "commodity.manage", "lot.verify", "inspection.approve", "seal.issue", "seal.revoke", "seal.scan",
        "auction.manage", "auction.approve", "sale.manage", "shipment.assign", "dispatch.authorize",
        "fraud.review", "ledger.view", "compliance.manage", "grievance.manage", "report.view",
        "report.approve", "document.verify", "audit.view", "lot.register",
    ] + YARD_OFFICER_PERMISSIONS,
    Role.INSPECTOR: ["inspection.perform", "seal.issue", "seal.scan", "lot.verify", "document.verify", "report.view"],
    Role.ACCOUNTS: ["payment.manage", "sale.manage", "report.view", "ledger.view",
                    "yard.view", "yard.payment", "yard.settle", "yard.solvency", "yard.charges"],
    Role.AUDITOR: ["audit.view", "ledger.view", "report.view", "fraud.review", "compliance.manage", "yard.view"],
    Role.COMMISSION_AGENT: ["yard.view", "yard.lot", "yard.auction", "yard.return", "yard.payment", "yard.settle"],
    Role.GATE_OPERATOR: ["yard.view", "yard.inward", "yard.exit_verify"],
    Role.WEIGHMENT_OPERATOR: ["yard.view", "yard.weigh"],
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

"""Role-aware sidebar navigation. Entries whose endpoint is not registered are skipped."""
from flask import current_app, request, url_for
from flask_login import current_user

from app.utils.permissions import Role

R = Role
ALL = R.ALL
STAFF = [R.APMC_OFFICER, R.INSPECTOR, R.ACCOUNTS, R.AUDITOR, R.ADMIN]

# (section, label, icon, endpoint, roles or None, permission or None)
NAV = [
    ("", "Dashboard", "🏠", "dashboard.index", None, None),
    ("Produce", "My Produce Lots", "🌾", "lots.index", [R.FARMER], None),
    ("Produce", "Produce Lots", "🌾", "lots.index", [R.APMC_OFFICER, R.INSPECTOR, R.ADMIN, R.AUDITOR], None),
    ("Produce", "Inspections", "🔬", "quality.index", [R.INSPECTOR, R.APMC_OFFICER, R.ADMIN], None),
    ("Produce", "Digital Seals", "🔏", "seals.index", None, None),
    ("Produce", "Scan Seal", "📷", "seals.scan", [R.INSPECTOR, R.APMC_OFFICER, R.TRANSPORTER, R.DRIVER, R.BUYER, R.ADMIN], None),
    ("Market", "Auctions", "🔨", "auctions.index", None, None),
    ("Market", "Sale Orders", "🧾", "orders.index", [R.FARMER, R.BUYER, R.APMC_OFFICER, R.ACCOUNTS, R.ADMIN, R.AUDITOR], None),
    ("Market", "Payments & Settlement", "💳", "payments.index", [R.ACCOUNTS, R.APMC_OFFICER, R.ADMIN, R.AUDITOR, R.BUYER, R.FARMER], None),
    ("Logistics", "Shipments", "🚚", "shipments.index", [R.TRANSPORTER, R.DRIVER, R.BUYER, R.FARMER, R.APMC_OFFICER, R.ADMIN, R.AUDITOR], None),
    ("Logistics", "Gate Dispatch", "🚧", "shipments.gate", [R.APMC_OFFICER, R.ADMIN], None),
    ("Logistics", "Fleet & Drivers", "🛻", "transporters.my_fleet", [R.TRANSPORTER], None),
    ("Yard Trade", "Yard Home", "🏟️", "yard.index", None, "yard.view"),
    ("Yard Trade", "Gate Inward", "🚪", "yard.inward_list", None, "yard.view"),
    ("Yard Trade", "Yard Lots", "🌾", "yard.lots_list", None, "yard.view"),
    ("Yard Trade", "Yard Stock", "📦", "yard.inventory_view", None, "yard.view"),
    ("Yard Trade", "Stock Corrections", "🧮", "yard.adjustments_list", None, "yard.stock_adjust"),
    ("Yard Trade", "Commission Agents", "🧑‍💼", "agents.index", None, "agent.manage"),
    ("Yard Trade", "Yard Locations", "📍", "agents.locations", None, "agent.manage"),
    ("Registry", "Farmers", "👨‍🌾", "farmers.index", [R.APMC_OFFICER, R.ADMIN, R.AUDITOR], None),
    ("Registry", "Buyers / Traders", "🏬", "buyers.index", [R.APMC_OFFICER, R.ACCOUNTS, R.ADMIN, R.AUDITOR], None),
    ("Registry", "Transporters", "🚛", "transporters.index", [R.APMC_OFFICER, R.ADMIN, R.AUDITOR], None),
    ("Registry", "KYC Verifications", "🪪", "kyc.index", [R.APMC_OFFICER, R.ADMIN, R.AUDITOR], None),
    ("Registry", "My Profile & KYC", "🪪", "auth.onboarding", [R.FARMER, R.BUYER, R.TRANSPORTER], None),
    ("Governance", "Fraud & Anomalies", "🚨", "fraud.index", [R.APMC_OFFICER, R.AUDITOR, R.ADMIN], None),
    ("Governance", "Blockchain Ledger", "⛓️", "ledger.index", [R.APMC_OFFICER, R.AUDITOR, R.ADMIN, R.ACCOUNTS], None),
    ("Governance", "Compliance", "📋", "compliance.index", [R.APMC_OFFICER, R.AUDITOR, R.ADMIN], None),
    ("Governance", "Grievances", "⚖️", "grievances.index", None, None),
    ("Governance", "Show-cause Notices", "📨", "compliance.my_notices", [R.FARMER, R.BUYER, R.TRANSPORTER], None),
    ("Governance", "Reports & Analytics", "📊", "reports.index", STAFF, None),
    ("Governance", "My Statements", "📄", "reports.my_statements", [R.FARMER], None),
    ("Governance", "Audit Trail", "🧭", "audit.index", [R.AUDITOR, R.ADMIN, R.APMC_OFFICER], None),
    ("System", "Documents", "📁", "documents.index", None, None),
    ("System", "Notifications", "🔔", "notifications.index", None, None),
    ("System", "APMC Settings", "🏛️", "apmc.index", [R.APMC_OFFICER, R.ADMIN], None),
    ("System", "Commodity Masters", "🧺", "commodities.index", [R.APMC_OFFICER, R.ADMIN, R.INSPECTOR], None),
    ("System", "Administration", "⚙️", "admin.index", [R.ADMIN], None),
]


def build_nav():
    if not current_user.is_authenticated:
        return []
    views = current_app.view_functions
    sections, seen = [], set()
    for section, label, icon, endpoint, roles, perm in NAV:
        if endpoint not in views or (endpoint, section) in seen:
            continue
        if roles and current_user.role not in roles and not (current_user.role == R.ADMIN and R.ADMIN in roles):
            continue
        if perm and not current_user.can(perm):
            continue
        seen.add((endpoint, section))
        active = request.endpoint == endpoint or (request.endpoint or "").split(".")[0] == endpoint.split(".")[0] \
            and endpoint.endswith(".index")
        if not sections or sections[-1][0] != section:
            sections.append((section, []))
        sections[-1][1].append({"label": label, "icon": icon, "url": url_for(endpoint), "active": active})
    return sections

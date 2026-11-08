"""Cross-module route smoke test: every GET page, for every role, must never raise a server error.

Parameterised routes are exercised with real seeded ids (lots, seals, auctions, orders, shipments, ...).
"""
import pytest
from flask import g

ROLES = ["admin", "officer", "inspector", "accounts", "auditor", "farmer", "buyer", "transporter", "driver"]

SKIP_ENDPOINTS = {"static", "auctions.stream", "auth.logout", "public.service_worker"}
SKIP_PREFIXES = ("/api/",)


def _param_values():
    from app.models import (
        Auction,
        Buyer,
        Document,
        Farmer,
        FraudAlert,
        Grievance,
        Inspection,
        Invoice,
        LedgerBlock,
        Payment,
        ProduceLot,
        ReportRecord,
        SaleOrder,
        Seal,
        Shipment,
        Transporter,
    )

    def first(model, attr="id"):
        row = model.query.first()
        return getattr(row, attr) if row else None

    seal = Seal.query.first()
    return {
        "lot_id": first(ProduceLot), "seal_id": seal.seal_id if seal else None, "auction_id": first(Auction),
        "order_id": first(SaleOrder), "shipment_id": first(Shipment), "farmer_id": first(Farmer),
        "buyer_id": first(Buyer), "transporter_id": first(Transporter), "inspection_id": first(Inspection),
        "invoice_id": first(Invoice), "payment_id": first(Payment), "alert_id": first(FraudAlert),
        "grievance_id": first(Grievance), "doc_id": first(Document), "report_id": first(ReportRecord),
        "height": first(LedgerBlock, "height"), "ref": seal.seal_id if seal else None,
        "checksum": first(ReportRecord, "data_checksum") or "0" * 64,
    }


def _urls(app):
    from flask import url_for

    params = _param_values()
    urls = []
    for rule in app.url_map.iter_rules():
        if "GET" not in rule.methods or rule.endpoint in SKIP_ENDPOINTS or rule.rule.startswith(SKIP_PREFIXES):
            continue
        args = {}
        ok = True
        for a in rule.arguments:
            if params.get(a) is None:
                ok = False
                break
            args[a] = params[a]
        if not ok:
            continue
        if rule.endpoint.endswith(("_pdf", ".export", ".download")) or "pdf" in rule.rule:
            continue  # covered by module tests; slow
        try:
            urls.append(url_for(rule.endpoint, **args))
        except Exception:  # noqa: BLE001 - routes needing extra args
            continue
    return sorted(set(urls))


@pytest.mark.parametrize("role", ROLES)
def test_no_server_errors(app, client, role):
    from tests.conftest import login

    g.pop("_login_user", None)
    r = login(client, role)
    assert r.status_code == 302
    failures = []
    for url in _urls(app):
        g.pop("_login_user", None)
        resp = client.get(url)
        if resp.status_code >= 500:
            failures.append((url, resp.status_code))
    assert not failures, f"{role}: server errors on {failures}"


def test_all_nav_endpoints_registered(app):
    from app.utils.nav import NAV

    missing = [ep for *_x, ep, _r, _p in NAV if ep not in app.view_functions]
    assert not missing, missing


def test_anonymous_redirected_from_protected_pages(app, client):
    for url in ["/dashboard/", "/lots/", "/auctions/", "/admin/", "/reports/", "/fraud/"]:
        r = client.get(url)
        assert r.status_code in (302, 401), url

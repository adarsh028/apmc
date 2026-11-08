"""Report generation for every code, all export formats, workflow, checksum verification, UI routes."""
import csv
import io
import json
from datetime import date, timedelta

import pytest
from openpyxl import load_workbook

from app.reports.definitions import REPORTS
from app.services.errors import PermissionDenied, ValidationError


def _params(code):
    from app.models import SaleOrder, Seal

    if code == "SLR":
        return {"seal": Seal.query.first().seal_id}
    if code == "FPS":
        return {"order": SaleOrder.query.first().order_no}
    return {}


@pytest.mark.parametrize("code", sorted(REPORTS))
def test_generate_and_export_every_report(app, users, code):
    from app.services import report_service

    off = users.officer
    rec = report_service.generate(code, off.apmc_id, date.today() - timedelta(days=30), date.today(), off,
                                  _params(code))
    snap = rec.snapshot
    assert rec.status == "DRAFT" and rec.version == 1 and len(rec.data_checksum) == 64
    assert snap["header"]["report_no"] == rec.report_no and snap["header"]["apmc_code"] == "AMT001"
    expected = REPORTS[code].columns
    assert snap["columns"][-len(expected):] == expected or code in ("FPS",)
    if code not in ("SLR", "FPS"):
        assert snap["columns"][0] == "Sr. No."
    for fmt in ("pdf", "qrpdf", "xlsx", "csv", "json", "html"):
        data, mime, name = report_service.export(rec, fmt, off)
        assert data and name.endswith(f"_V1.{'pdf' if fmt == 'qrpdf' else fmt}") or name.endswith("_V1_QR.pdf")
        if fmt in ("pdf", "qrpdf"):
            assert data[:4] == b"%PDF"
        elif fmt == "xlsx":
            wb = load_workbook(io.BytesIO(data))
            assert wb.active.title == code
        elif fmt == "csv":
            rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
            assert rows[1] == snap["columns"]
        elif fmt == "json":
            assert json.loads(data)["checksum"] == rec.data_checksum
        else:
            assert b"<table" in data


def test_report_content_sanity(app, users):
    from app.services import report_service

    off = users.officer
    dms = report_service.generate("DMS", off.apmc_id, date.today() - timedelta(days=30), date.today(), off)
    indicators = {r[1]: r[2] for r in dms.snapshot["rows"]}
    assert len(indicators) == 14
    assert indicators["Digital Seals Generated"] >= 4 and indicators["Sales Completed"] >= 2
    frr = report_service.generate("FRR", off.apmc_id, date.today() - timedelta(days=30), date.today(), off)
    summary = dict(frr.snapshot["sections"][0]["rows"])
    assert summary["Total farmers approved"] == 3
    assert all("XXXX-XXXX-" in r[4] for r in frr.snapshot["rows"])  # only masked UIDs
    mis = report_service.generate("MIS", off.apmc_id, date.today().replace(day=1), date.today(), off)
    titles = [s["title"] for s in mis.snapshot["sections"]]
    assert len(titles) == 14 and titles[-1].startswith("14. Recommendations")


def test_versions_and_file_names(app, users):
    from app.services import report_service

    off = users.officer
    d = date(2026, 8, 1)
    r1 = report_service.generate("FRR", off.apmc_id, d, date(2026, 8, 31), off)
    r2 = report_service.generate("FRR", off.apmc_id, d, date(2026, 8, 31), off)
    assert r2.version == 2
    assert report_service.file_name(r1, "pdf") == "FARMER_REG_AMT001_2026-08_V1.pdf"
    r3 = report_service.generate("AUR", off.apmc_id, date(2026, 8, 5), date(2026, 8, 5), off)
    assert report_service.file_name(r3, "xlsx") == "AUCTION_REPORT_AMT001_2026-08-05_V1.xlsx"
    r4 = report_service.generate("PSR", off.apmc_id, date(2026, 8, 3), date(2026, 8, 9), off)
    assert report_service.file_name(r4, "csv") == "PAYMENT_SETTLEMENT_AMT001_2026-08-03_2026-08-09_V1.csv"


def test_workflow_maker_checker_and_verify(app, users, db):
    from app.models import LedgerEntry
    from app.services import report_service

    rec = report_service.generate("STR", users.officer.apmc_id, date.today() - timedelta(days=7), date.today(),
                                  users.officer)
    with pytest.raises(ValidationError):
        report_service.transition(rec, "APPROVED", users.officer2)  # must go through review first
    report_service.transition(rec, "UNDER_REVIEW", users.officer)
    report_service.transition(rec, "VERIFIED", users.auditor)
    with pytest.raises(ValidationError):
        report_service.transition(rec, "APPROVED", users.officer)  # generator cannot approve own report
    with pytest.raises(PermissionDenied):
        report_service.transition(rec, "APPROVED", users.inspector)
    report_service.transition(rec, "APPROVED", users.officer2)
    assert LedgerEntry.query.filter_by(event_type="REPORT_APPROVED", entity_ref=rec.report_no).count() == 1
    report_service.transition(rec, "FINAL", users.officer2)
    _, res = report_service.verify(rec.data_checksum)
    assert res == {"exists": True, "intact": True, "signature_valid": True, "status": "FINAL", "official": True}
    snap = dict(rec.snapshot)
    snap["rows"] = snap["rows"][:-1] + [["forged"]]
    rec.snapshot = snap
    db.session.flush()
    _, res = report_service.verify(rec.data_checksum)
    assert not res["intact"]
    _, res = report_service.verify("0" * 64)
    assert res == {"exists": False}


def test_required_params_and_permissions(app, users):
    from app.services import report_service

    with pytest.raises(ValidationError):
        report_service.generate("SLR", users.officer.apmc_id, date.today(), date.today(), users.officer)
    with pytest.raises(PermissionDenied):
        report_service.generate("FRR", users.officer.apmc_id, date.today(), date.today(), users.farmer)
    with pytest.raises(ValidationError):
        report_service.generate("FRR", 1, date.today(), date.today() - timedelta(days=1), users.officer)


def test_report_routes(login_as, users):
    c = login_as("officer")
    assert c.get("/reports/").status_code == 200
    r = c.post("/reports/", data={"code": "DMS", "date_from": date.today().isoformat(),
                                  "date_to": date.today().isoformat()})
    assert r.status_code == 302
    rid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    assert c.get(f"/reports/{rid}").status_code == 200
    for fmt in ("pdf", "xlsx", "csv", "json", "html", "qrpdf"):
        resp = c.get(f"/reports/{rid}/export/{fmt}")
        assert resp.status_code == 200 and "filename=" in resp.headers["Content-Disposition"]
    r = c.post(f"/reports/{rid}/status", data={"status": "UNDER_REVIEW"})
    assert r.status_code == 302
    assert c.get("/reports/analytics?days=30").status_code == 200
    from app.models import ReportRecord

    rec = ReportRecord.query.get(rid)
    c.post("/auth/logout")
    from flask import g

    g.pop("_login_user", None)
    pub = c.get(f"/reports/verify/{rec.data_checksum}")
    assert pub.status_code == 200 and b"GENUINE" in pub.data
    assert b"Indicator" not in pub.data  # no data rows on public page


def test_farmer_statements(login_as):
    from app.models import SaleOrder

    c = login_as("farmer")
    assert c.get("/reports/my-statements").status_code == 200
    from app.models import User

    farmer = User.query.filter_by(username="farmer").first().party
    order = SaleOrder.query.filter_by(farmer_id=farmer.id).first()
    r = c.post("/reports/my-statements", data={"order": order.order_no, "fmt": "pdf"})
    assert r.status_code == 200 and r.data[:4] == b"%PDF"
    other = SaleOrder.query.filter(SaleOrder.farmer_id != farmer.id).first()
    if other:
        assert c.post("/reports/my-statements", data={"order": other.order_no}).status_code == 403
    assert c.get("/reports/").status_code == 403

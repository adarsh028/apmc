"""Scheduled job registry. Each job runs in its own transaction and is recorded in JobRun."""
import traceback

from app.extensions import db
from app.models.admin import JobRun
from app.utils.helpers import utcnow


def _close_auctions():
    from app.services import auction_service

    return f"{auction_service.tick_all()} auction(s) advanced"


def _expire_unpaid_orders():
    from app.services import sale_service

    return f"{sale_service.expire_unpaid()} unpaid order(s) cancelled"


def _document_expiry():
    from app.services import document_service, kyc_service, settings_service

    days = int(settings_service.get("documents.expiry_reminder_days"))
    k = kyc_service.expire_and_remind(days)
    d = document_service.expiry_reminders(days)
    return f"KYC expired {k['expired']}, reminded {k['reminded']}; documents reminded {d}"


def _fraud_sweep():
    from app.services import fraud_service

    return str(fraud_service.sweep())


def _shipment_delays():
    from app.services import shipment_service

    return f"{shipment_service.check_all_delays()} delayed shipment(s)"


def _retry_notifications():
    from app.services import notification_service, payment_service

    n = notification_service.retry_failed()
    s = payment_service.retry_failed_settlements()
    return f"{n} notification(s), {s} settlement(s) retried"


def _grievance_sla():
    from app.services import grievance_service

    return f"{grievance_service.mark_sla_breaches()} SLA breach(es) flagged"


def _compliance_scan():
    from app.services import compliance_service

    return str(compliance_service.run_automated_checks(None))


def _seal_ledger_block():
    from app.services import ledger_service

    b = ledger_service.seal_pending_block()
    return f"block {b.height} sealed" if b else "no pending entries"


def _nightly_backup():
    from app.services import backup_service

    rec = backup_service.create_backup(None, note="Nightly scheduled backup")
    return f"backup {rec.filename}"


def _daily_summary():
    from datetime import date

    from app.models.apmc import Apmc
    from app.services import report_service

    n = 0
    for apmc in Apmc.query.filter_by(active=True):
        report_service.generate("DMS", apmc.id, date.today(), date.today(), None)
        n += 1
    return f"{n} daily market summary report(s)"


def _reconcile():
    from app.services import payment_service

    r = payment_service.reconcile(None)
    return f"reconciled {r.matched}/{r.checked}"


JOBS = {
    "close_auctions": (_close_auctions, {"minutes": 1}, "Advance auction states (start/close/farmer deadline)"),
    "expire_unpaid_orders": (_expire_unpaid_orders, {"minutes": 30}, "Cancel orders not paid within due time"),
    "shipment_delays": (_shipment_delays, {"minutes": 15}, "Detect delayed shipments"),
    "retry_notifications": (_retry_notifications, {"minutes": 10}, "Retry failed notifications & settlements"),
    "fraud_sweep": (_fraud_sweep, {"hours": 1}, "Integrity sweep (audit chain, ledger)"),
    "grievance_sla": (_grievance_sla, {"hours": 1}, "Flag grievance SLA breaches"),
    "seal_ledger_block": (_seal_ledger_block, {"hours": 1}, "Seal pending ledger entries into a block"),
    "reconcile_payments": (_reconcile, {"hours": 6}, "Reconcile payments with gateway"),
    "document_expiry": (_document_expiry, {"hours": 24}, "Expire KYC / remind expiring documents"),
    "compliance_scan": (_compliance_scan, {"hours": 24}, "Run automated compliance rules"),
    "daily_summary": (_daily_summary, {"hours": 24}, "Generate daily market summary reports"),
    "nightly_backup": (_nightly_backup, {"hours": 24}, "Database backup"),
}


def run_job(name, trigger="MANUAL"):
    fn = JOBS[name][0]
    run = JobRun(job_name=name, trigger=trigger, started_at=utcnow(), status="RUNNING")
    db.session.add(run)
    db.session.commit()
    run_id = run.id
    try:
        out = fn()
        db.session.commit()
        run = db.session.get(JobRun, run_id)
        run.status, run.output = "SUCCESS", str(out)[:4000]
    except Exception:  # noqa: BLE001
        db.session.rollback()
        run = db.session.get(JobRun, run_id)
        run.status, run.output = "FAILED", traceback.format_exc()[-4000:]
    run.finished_at = utcnow()
    db.session.commit()
    return run

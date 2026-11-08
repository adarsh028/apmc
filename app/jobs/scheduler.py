"""APScheduler wiring (enabled with SCHEDULER_ENABLED=true; run in a single process)."""
import logging

from apscheduler.schedulers.background import BackgroundScheduler

log = logging.getLogger("apmc.jobs")
_scheduler = None


def start_scheduler(app):
    global _scheduler
    if _scheduler is not None:
        return _scheduler
    from app.jobs.registry import JOBS, run_job

    _scheduler = BackgroundScheduler(daemon=True, timezone="UTC")

    def make(name):
        def _run():
            with app.app_context():
                run_job(name, trigger="SCHEDULE")
        return _run

    for name, (_fn, interval, _desc) in JOBS.items():
        _scheduler.add_job(make(name), "interval", id=name, replace_existing=True, max_instances=1, coalesce=True,
                           **interval)
    _scheduler.start()
    log.info("scheduler started with %d jobs", len(JOBS))
    return _scheduler


def scheduler_state():
    if _scheduler is None:
        return {}
    return {j.id: j.next_run_time for j in _scheduler.get_jobs()}

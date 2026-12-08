"""Flask CLI commands."""
import click
from flask.cli import with_appcontext

from app.extensions import db


def register_cli(app):
    @app.cli.command("init-db")
    @click.option("--drop", is_flag=True, help="Drop all tables first (DANGER)")
    @with_appcontext
    def init_db(drop):
        """Create all tables and install audit immutability triggers."""
        from app.services import audit_service

        if drop:
            db.drop_all()
        db.create_all()
        audit_service.install_db_triggers()
        from app.services.yard import inventory as yard_inventory

        yard_inventory.install_db_triggers()
        click.echo("Database initialised.")

    @app.cli.command("seed")
    @click.option("--no-samples", is_flag=True, help="Only master data and demo users")
    @with_appcontext
    def seed(no_samples):
        """Load master data, demo users and lifecycle sample data."""
        from app.seed import DEMO_PASSWORD, run_all

        run_all(with_samples=not no_samples)
        click.echo(f"Seed complete. Demo users (password {DEMO_PASSWORD}): admin, officer, officer2, inspector, "
                   "inspector2, accounts, auditor, farmer, farmer2, farmer3, buyer, buyer2, buyer3, transporter, driver")
        click.echo("Yard Trade users: gateop (gate operator), weigher (weighment operator), "
                   "agent1 / agent2 / agent3 (commission agents)")

    @app.cli.command("run-jobs")
    @click.argument("names", nargs=-1)
    @with_appcontext
    def run_jobs(names):
        """Run scheduled jobs once (all, or the given names)."""
        from app.jobs.registry import JOBS, run_job

        for name in names or JOBS.keys():
            r = run_job(name, trigger="CLI")
            click.echo(f"{name:22s} {r.status:8s} {r.output[:200] if r.output else ''}")

    @app.cli.command("verify-ledger")
    @with_appcontext
    def verify_ledger():
        """Verify the blockchain ledger and the audit hash chain."""
        from app.services import audit_service, ledger_service

        res = ledger_service.verify_chain()
        ok, n, broken = audit_service.verify_chain()
        click.echo(f"Ledger: {'OK' if res['ok'] else 'TAMPERED'} entries={res['entries']} blocks={res['blocks']}")
        for p in res["problems"][:20]:
            click.echo(f"  ! {p}")
        click.echo(f"Audit chain: {'OK' if ok else f'BROKEN at id {broken}'} ({n} rows checked)")

    @app.cli.command("backup")
    @with_appcontext
    def backup():
        """Create a database backup."""
        from app.services import backup_service

        rec = backup_service.create_backup(None, note="CLI backup")
        click.echo(f"Backup written: {rec.filename} ({rec.size_bytes} bytes) sha256={rec.sha256[:16]}")

    @app.cli.command("simulate-trip")
    @click.argument("shipment_no")
    @click.option("--steps", default=10)
    @click.option("--deviate-at", type=int, default=None, help="Inject a route deviation at this step")
    @with_appcontext
    def simulate_trip(shipment_no, steps, deviate_at):
        """Replay GPS points along a dispatched shipment's route."""
        from app.integrations.gps.simulator import simulate_trip as sim
        from app.models.shipment import Shipment
        from app.services import shipment_service

        sh = Shipment.query.filter_by(shipment_no=shipment_no).first()
        if not sh:
            raise click.ClickException("Shipment not found")
        for i, (lat, lng) in enumerate(sim(sh.route_waypoints, steps, deviate_at)):
            if i == 0:
                continue
            pt = shipment_service.add_point(sh, lat, lng, "SIMULATOR")
            click.echo(f"{i:3d} {lat:.5f},{lng:.5f} deviation={pt.deviation_km}km remaining={pt.remaining_km}km")
        db.session.commit()

    @app.cli.command("create-admin")
    @click.option("--username", prompt=True)
    @click.option("--full-name", prompt=True)
    @click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
    @with_appcontext
    def create_admin(username, full_name, password):
        from app.services import auth_service
        from app.utils.permissions import Role

        auth_service.register({"username": username, "full_name": full_name, "password": password}, role=Role.ADMIN,
                              created_by=True)
        db.session.commit()
        click.echo("Administrator created.")

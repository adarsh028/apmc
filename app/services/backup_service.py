"""Module 25 - Backup & recovery."""
import os
import shutil
import sqlite3

from flask import current_app

from app.extensions import db
from app.models.admin import BackupRecord
from app.services import audit_service
from app.services.errors import ValidationError
from app.utils.crypto import sha256_hex
from app.utils.helpers import utcnow


def _sqlite_path():
    uri = current_app.config["SQLALCHEMY_DATABASE_URI"]
    if not uri.startswith("sqlite:///"):
        return None
    return uri.replace("sqlite:///", "", 1)


def create_backup(actor, note=None):
    folder = current_app.config["BACKUP_FOLDER"]
    os.makedirs(folder, exist_ok=True)
    stamp = utcnow().strftime("%Y%m%d_%H%M%S")
    path = _sqlite_path()
    if path:
        fname = f"apmc_backup_{stamp}.db"
        dest = os.path.join(folder, fname)
        db.session.commit()
        src = sqlite3.connect(path)
        dst = sqlite3.connect(dest)
        with dst:
            src.backup(dst)  # online, consistent copy
        src.close()
        dst.close()
    else:
        fname = f"apmc_backup_{stamp}.txt"
        dest = os.path.join(folder, fname)
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write("PostgreSQL backups are taken with:\n"
                     "  pg_dump --format=custom --file=apmc_$(date +%F).dump $DATABASE_URL\n"
                     "Restore with: pg_restore --clean --dbname=$DATABASE_URL <file>\n")
    with open(dest, "rb") as fh:
        digest = sha256_hex(fh.read())
    rec = BackupRecord(filename=fname, size_bytes=os.path.getsize(dest), sha256=digest,
                       created_by_id=getattr(actor, "id", None), note=note)
    db.session.add(rec)
    audit_service.log("backup_created", "SYSTEM", rec, user=actor, remarks=fname)
    db.session.commit()
    return rec


def verify_backup(rec):
    path = os.path.join(current_app.config["BACKUP_FOLDER"], rec.filename)
    if not os.path.exists(path):
        return False
    with open(path, "rb") as fh:
        return sha256_hex(fh.read()) == rec.sha256


def restore_backup(rec, actor):
    """Restores a SQLite snapshot (a safety backup of the current DB is taken first)."""
    path = _sqlite_path()
    if not path:
        raise ValidationError("Online restore is supported for SQLite only; use pg_restore for PostgreSQL")
    if not verify_backup(rec):
        raise ValidationError("Backup file missing or checksum mismatch")
    safety = create_backup(actor, note=f"Automatic safety backup before restoring {rec.filename}")
    src_path = os.path.join(current_app.config["BACKUP_FOLDER"], rec.filename)
    filename, safety_name = rec.filename, safety.filename
    db.session.remove()
    db.engine.dispose()
    shutil.copyfile(src_path, path)
    r = BackupRecord.query.filter_by(filename=filename).first()
    if r is None:  # restored DB predates this record
        r = BackupRecord(filename=filename, note="restored")
        db.session.add(r)
    r.restored_at = utcnow()
    audit_service.log("backup_restored", "SYSTEM", entity_type="BackupRecord", entity_id=filename,
                      remarks=f"safety copy {safety_name}")
    db.session.commit()
    return r

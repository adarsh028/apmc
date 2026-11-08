"""Module 18 (UI) - Blockchain / tamper-evident ledger explorer."""
from flask import Blueprint, flash, render_template, request, session, url_for
from flask_login import login_required

from app.models.governance import LedgerBlock, LedgerEntry
from app.models.seal import Seal, SealEvent
from app.services import ledger_service
from app.utils.helpers import paginate
from app.utils.permissions import permission_required
from app.utils.web import run

bp = Blueprint("ledger", __name__, url_prefix="/ledger")


def _run(fn, success=None, redirect_to=None, error_redirect=None):
    """run() whose errors return to the same page (POST-only endpoints have no GET fallback)."""
    if error_redirect is None and isinstance(redirect_to, str):
        error_redirect = redirect_to
    return run(fn, success, redirect_to, error_redirect)


@bp.get("/")
@login_required
@permission_required("ledger.view")
def index():
    blocks = LedgerBlock.query.order_by(LedgerBlock.height.desc()).limit(20).all()
    block_rows = [{"b": b, "sig_ok": ledger_service.block_signature_ok(b)} for b in blocks]
    q = LedgerEntry.query
    if request.args.get("event_type"):
        q = q.filter(LedgerEntry.event_type == request.args["event_type"])
    if request.args.get("block") == "pending":
        q = q.filter(LedgerEntry.block_id.is_(None))
    page = paginate(q, search_fields=[LedgerEntry.entity_ref, LedgerEntry.tx_ref, LedgerEntry.entry_hash,
                                      LedgerEntry.payload_hash],
                    sort_fields={"seq": LedgerEntry.seq}, default_sort=LedgerEntry.seq.desc())
    pending = LedgerEntry.query.filter(LedgerEntry.block_id.is_(None)).count()
    event_types = [r[0] for r in LedgerEntry.query.with_entities(LedgerEntry.event_type).distinct().order_by(
        LedgerEntry.event_type)]
    verify = session.pop("ledger_verify", None)
    return render_template("ledger/index.html", blocks=block_rows, page=page, pending=pending,
                           total=LedgerEntry.query.count(), block_count=LedgerBlock.query.count(),
                           event_types=event_types, verify=verify)


@bp.post("/verify")
@login_required
@permission_required("ledger.view")
def verify():
    from app.services import audit_service

    res = ledger_service.verify_chain()
    a_ok, a_n, a_broken = audit_service.verify_chain()
    session["ledger_verify"] = {"ok": res["ok"], "entries": res["entries"], "blocks": res["blocks"],
                                "problems": res["problems"][:50], "audit_ok": a_ok, "audit_rows": a_n,
                                "audit_broken": a_broken}
    audit_service.log("ledger_verified", "SYSTEM", entity_type="Ledger", entity_id="chain",
                      result="SUCCESS" if res["ok"] else "FAILURE", remarks=f"{len(res['problems'])} problem(s)")
    from app.extensions import db

    db.session.commit()
    flash("Ledger and audit chain verified - no tampering detected." if res["ok"] and a_ok else
          "Integrity problems detected - see details below.", "success" if res["ok"] and a_ok else "danger")
    return _run(lambda: None, redirect_to=url_for("ledger.index"))[1]


@bp.post("/seal-block")
@login_required
@permission_required("ledger.view")
def seal_block():
    b, resp, _ = _run(ledger_service.seal_pending_block, redirect_to=url_for("ledger.index"))
    if b is not None:
        flash(f"Block #{b.height} sealed with {b.entry_count} entries (Merkle root {b.merkle_root[:16]}…).", "success")
    else:
        flash("No pending entries to seal.", "info")
    return resp


@bp.get("/blocks/<int:height>")
@login_required
@permission_required("ledger.view")
def block(height):
    from flask import abort

    from app.integrations.blockchain.simulated import merkle_root

    b = LedgerBlock.query.filter_by(height=height).first()
    if b is None:
        abort(404)
    entries = b.entries.all()
    return render_template("ledger/block.html", b=b, entries=entries,
                           merkle_ok=merkle_root([e.entry_hash for e in entries]) == b.merkle_root,
                           sig_ok=ledger_service.block_signature_ok(b))


@bp.get("/entity/<path:ref>")
@login_required
@permission_required("ledger.view")
def entity(ref):
    entries = ledger_service.entries_for(ref)
    seal = Seal.query.filter_by(seal_id=ref).first()
    events = []
    if seal:
        for ev in SealEvent.query.filter_by(seal_id=seal.id).order_by(SealEvent.id).all():
            events.append({"ev": ev, "verified": ledger_service.verify_seal_event(ev)})
    integ = None
    if seal:
        from app.services import seal_service

        integ = seal_service.integrity(seal)
    return render_template("ledger/entity.html", ref=ref, entries=entries, seal=seal, events=events, integ=integ)

"""Module 20 - Grievance & dispute management."""
from datetime import timedelta

from flask import current_app

from app.extensions import db
from app.models.governance import Grievance, GrievanceNote
from app.services import audit_service, notification_service
from app.services.errors import PermissionDenied, ValidationError
from app.utils.helpers import utcnow
from app.utils.ids import next_id

CATEGORIES = ["QUALITY", "QUANTITY", "PAYMENT", "TRANSPORT", "DELIVERY", "SEAL", "REGISTRATION", "AUCTION", "OTHER"]
PRIORITIES = ["LOW", "MEDIUM", "HIGH"]
FLOW = {
    "OPEN": ["ASSIGNED", "REJECTED"],
    "ASSIGNED": ["INVESTIGATING", "REJECTED"],
    "INVESTIGATING": ["HEARING", "RESOLVED"],
    "HEARING": ["RESOLVED"],
    "RESOLVED": ["CLOSED", "APPEALED"],
    "APPEALED": ["RESOLVED", "CLOSED"],
    "REJECTED": ["APPEALED"],
    "CLOSED": [],
}
RESOLUTIONS = ["IN_FAVOUR_COMPLAINANT", "AGAINST_COMPLAINANT", "PARTIAL", "WITHDRAWN", "NO_FAULT"]


def _note(g, user, ntype, content, hearing_at=None, attendees=None, internal=False):
    db.session.add(GrievanceNote(grievance_id=g.id, author_id=user.id, note_type=ntype, content=content,
                                 hearing_at=hearing_at, attendees=attendees, internal=internal, created_at=utcnow()))


def file(user, category, subject, description, related_type=None, related_id=None, related_ref=None,
         priority="MEDIUM", apmc_id=None):
    if category not in CATEGORIES:
        raise ValidationError("Invalid category")
    if priority not in PRIORITIES:
        raise ValidationError("Invalid priority")
    if not subject or not description or len(description) < 10:
        raise ValidationError("Subject and a description (min 10 characters) are required")
    hours = current_app.config["GRIEVANCE_SLA_HOURS"][priority]
    g = Grievance(grievance_no=next_id("grievance", utcnow().strftime("%Y")), apmc_id=apmc_id or user.apmc_id,
                  complainant_id=user.id, stakeholder_type=user.role, category=category, related_type=related_type,
                  related_id=related_id, related_ref=related_ref, subject=subject[:200], description=description,
                  priority=priority, status="OPEN", sla_due_at=utcnow() + timedelta(hours=hours))
    if g.apmc_id is None and user.party is not None:
        g.apmc_id = getattr(user.party, "apmc_id", None)
    db.session.add(g)
    db.session.flush()
    _note(g, user, "STATUS", "Grievance registered")
    audit_service.log("grievance_filed", "RECORD", g, user=user)
    notification_service.notify(user, "grievance.update", {"grievance_no": g.grievance_no, "status": "OPEN",
                                                           "note": "Your grievance has been registered."},
                                link=f"/grievances/{g.id}")
    from app.utils.permissions import Role

    notification_service.notify_role(Role.APMC_OFFICER, "grievance.update", {
        "grievance_no": g.grievance_no, "status": "OPEN", "note": f"{category}: {subject}"},
        link=f"/grievances/{g.id}", apmc_id=g.apmc_id)
    return g


def _move(g, new, user, note=None):
    if new not in FLOW.get(g.status, []):
        raise ValidationError(f"Cannot move grievance from {g.status} to {new}")
    old = g.status
    g.status = new
    _note(g, user, "STATUS", f"{old} -> {new}" + (f": {note}" if note else ""))
    audit_service.log("grievance_status", "APPROVAL", g, changes=[f"{old}->{new}"], remarks=note, user=user)
    notification_service.notify(g.complainant, "grievance.update", {"grievance_no": g.grievance_no, "status": new,
                                                                    "note": note or ""}, link=f"/grievances/{g.id}")


def _officer(user):
    if not user.can("grievance.manage"):
        raise PermissionDenied("Not authorised")


def assign(g, officer, assignee):
    _officer(officer)
    if not assignee.can("grievance.manage"):
        raise ValidationError("Assignee must be an APMC officer")
    g.assigned_officer_id, g.assigned_at = assignee.id, utcnow()
    if g.status == "OPEN":
        _move(g, "ASSIGNED", officer, f"Assigned to {assignee.full_name}")
    else:
        _note(g, officer, "STATUS", f"Re-assigned to {assignee.full_name}")
    notification_service.notify(assignee, "grievance.update", {"grievance_no": g.grievance_no, "status": g.status,
                                                               "note": "Assigned to you"}, link=f"/grievances/{g.id}")
    return g


def add_note(g, user, content, internal=False):
    if not content:
        raise ValidationError("Note cannot be empty")
    if user.id != g.complainant_id and not user.can("grievance.manage"):
        raise PermissionDenied("Not authorised")
    if internal and not user.can("grievance.manage"):
        internal = False
    ntype = "INVESTIGATION" if user.can("grievance.manage") else "NOTE"
    _note(g, user, ntype, content, internal=internal)
    if g.status == "ASSIGNED" and user.can("grievance.manage"):
        _move(g, "INVESTIGATING", user, "Investigation started")
    return g


def schedule_hearing(g, officer, hearing_at, attendees, agenda):
    _officer(officer)
    if hearing_at is None or hearing_at < utcnow():
        raise ValidationError("Hearing must be scheduled in the future")
    if g.status == "ASSIGNED":
        _move(g, "INVESTIGATING", officer)
    if g.status == "INVESTIGATING":
        _move(g, "HEARING", officer, f"Hearing on {hearing_at:%d-%m-%Y %H:%M}")
    _note(g, officer, "HEARING", agenda or "Hearing scheduled", hearing_at=hearing_at, attendees=attendees)
    return g


def decide(g, officer, resolution, decision, compensation=None):
    _officer(officer)
    if resolution not in RESOLUTIONS:
        raise ValidationError("Invalid resolution")
    if not decision:
        raise ValidationError("Decision text is required")
    if g.status in ("OPEN", "ASSIGNED"):
        _move(g, "ASSIGNED", officer) if g.status == "OPEN" else None
        _move(g, "INVESTIGATING", officer)
    g.decision, g.resolution, g.compensation_amount = decision, resolution, compensation or None
    g.resolved_at = utcnow()
    if g.sla_due_at and g.resolved_at > g.sla_due_at:
        g.sla_breached = True
    _note(g, officer, "DECISION", f"{resolution}: {decision}")
    _move(g, "RESOLVED", officer, resolution)
    return g


def reject(g, officer, reason):
    _officer(officer)
    if not reason:
        raise ValidationError("Reason required")
    g.decision = reason
    _move(g, "REJECTED", officer, reason)
    return g


def close(g, user, satisfaction=None):
    if user.id != g.complainant_id and not user.can("grievance.manage"):
        raise PermissionDenied("Not authorised")
    if satisfaction:
        g.satisfaction = max(1, min(5, int(satisfaction)))
    g.closed_at = utcnow()
    _move(g, "CLOSED", user, "Closed")
    return g


def appeal(g, user, reason):
    if user.id != g.complainant_id:
        raise PermissionDenied("Only the complainant can appeal")
    if not reason or len(reason) < 10:
        raise ValidationError("Please give reasons for the appeal")
    g.appeal_reason, g.appeal_status = reason, "FILED"
    _note(g, user, "APPEAL", reason)
    _move(g, "APPEALED", user, "Appeal filed")
    return g


def decide_appeal(g, officer, uphold, decision):
    _officer(officer)
    if g.status != "APPEALED":
        raise ValidationError("No appeal pending")
    g.appeal_status = "UPHELD" if uphold else "OVERTURNED"
    g.appeal_decided_at = utcnow()
    _note(g, officer, "DECISION", f"Appeal {g.appeal_status}: {decision}")
    if uphold:
        g.closed_at = utcnow()
        _move(g, "CLOSED", officer, "Original decision upheld")
    else:
        g.decision = decision
        _move(g, "RESOLVED", officer, "Decision revised on appeal")
    return g


def mark_sla_breaches():
    n = 0
    for g in Grievance.query.filter(Grievance.status.in_(["OPEN", "ASSIGNED", "INVESTIGATING", "HEARING"]),
                                    Grievance.sla_due_at < utcnow(), Grievance.sla_breached.is_(False)):
        g.sla_breached = True
        n += 1
    return n


def analytics(apmc_id=None):
    q = Grievance.query
    if apmc_id:
        q = q.filter(Grievance.apmc_id == apmc_id)
    rows = q.all()
    by_cat, by_status = {}, {}
    res_hours = []
    for g in rows:
        by_cat[g.category] = by_cat.get(g.category, 0) + 1
        by_status[g.status] = by_status.get(g.status, 0) + 1
        if g.resolved_at:
            res_hours.append((g.resolved_at - g.created_at).total_seconds() / 3600)
    return {"total": len(rows), "by_category": by_cat, "by_status": by_status,
            "avg_resolution_hours": round(sum(res_hours) / len(res_hours), 1) if res_hours else None,
            "sla_breached": sum(1 for g in rows if g.sla_breached),
            "avg_satisfaction": round(sum(g.satisfaction for g in rows if g.satisfaction) /
                                      max(1, sum(1 for g in rows if g.satisfaction)), 2)}


def visible_query(user):
    q = Grievance.query
    if user.can("grievance.manage"):
        if user.apmc_id and user.role != "admin":
            q = q.filter((Grievance.apmc_id == user.apmc_id) | (Grievance.apmc_id.is_(None)))
        return q
    return q.filter(Grievance.complainant_id == user.id)

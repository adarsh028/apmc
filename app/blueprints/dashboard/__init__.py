"""Role-specific dashboards."""
from flask import Blueprint, redirect, render_template, url_for
from flask_login import current_user, login_required

from app.services import dashboard_service
from app.utils.permissions import Role

bp = Blueprint("dashboard", __name__, url_prefix="/dashboard")


@bp.get("/")
@login_required
def index():
    r = current_user.role
    if r in Role.YARD:
        return redirect(url_for("yard.index"))
    if r == Role.FARMER:
        return render_template("dashboard/farmer.html", d=dashboard_service.farmer(current_user))
    if r == Role.BUYER:
        return render_template("dashboard/buyer.html", d=dashboard_service.buyer(current_user))
    if r == Role.TRANSPORTER:
        return render_template("dashboard/transporter.html", d=dashboard_service.transporter(current_user))
    if r == Role.DRIVER:
        return render_template("dashboard/driver.html", d=dashboard_service.driver(current_user))
    if r == Role.ACCOUNTS:
        return render_template("dashboard/staff.html", d=dashboard_service.accounts(current_user))
    return render_template("dashboard/staff.html", d=dashboard_service.staff(current_user))

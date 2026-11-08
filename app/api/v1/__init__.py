"""REST API v1."""
from flask import Blueprint

api_bp = Blueprint("api", __name__, url_prefix="/api/v1")

from app.api.v1 import routes  # noqa: E402,F401

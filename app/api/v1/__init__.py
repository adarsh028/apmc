"""REST API v1 (prefix /api/v1). Docs: /api/docs (Swagger UI) and /api/v1/openapi.json."""
from flask import Blueprint

api_bp = Blueprint("api", __name__, url_prefix="/api/v1")

from app.api.v1 import routes  # noqa: E402,F401


@api_bp.record_once
def _register_root_docs(state):
    # convenience alias outside the versioned prefix: /api/docs
    state.app.add_url_rule("/api/docs", "api_docs", routes.docs)

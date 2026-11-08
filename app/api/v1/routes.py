"""Placeholder - full API implemented in later milestone."""
from flask import jsonify

from app.api.v1 import api_bp


@api_bp.get("/health")
def health():
    return jsonify({"status": "ok"})

"""Production WSGI entry point (e.g. `waitress-serve --port 8000 wsgi:app` or gunicorn)."""
from app import create_app

app = create_app("production")

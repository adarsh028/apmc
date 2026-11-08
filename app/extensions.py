"""Flask extension singletons."""
from flask import request, session
from flask_babel import Babel
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_wtf import CSRFProtect
from sqlalchemy import MetaData

naming_convention = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

db = SQLAlchemy(metadata=MetaData(naming_convention=naming_convention))
migrate = Migrate()
login_manager = LoginManager()
csrf = CSRFProtect()
limiter = Limiter(key_func=get_remote_address)
babel = Babel()


def select_locale():
    from flask import current_app
    from flask_login import current_user

    langs = list(current_app.config["LANGUAGES"].keys())
    lang = request.args.get("lang")
    if lang in langs:
        session["lang"] = lang
        return lang
    if session.get("lang") in langs:
        return session["lang"]
    try:
        if current_user.is_authenticated and current_user.preferred_lang in langs:
            return current_user.preferred_lang
    except Exception:  # noqa: BLE001 - outside request/user loading
        pass
    return request.accept_languages.best_match(langs) or "en"

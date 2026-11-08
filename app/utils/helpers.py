"""Generic helpers: pagination, parsing, time."""
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from flask import current_app, request
from sqlalchemy import asc, desc, or_


def utcnow() -> datetime:
    """Naive UTC timestamp (stored consistently in all databases)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def money(v) -> Decimal:
    if v is None or v == "":
        return Decimal("0.00")
    return Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def qty(v) -> Decimal:
    if v is None or v == "":
        return Decimal("0.000")
    return Decimal(str(v)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def to_decimal(v, default=None):
    try:
        if v is None or str(v).strip() == "":
            return default
        return Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        return default


def to_float(v, default=None):
    try:
        if v is None or str(v).strip() == "":
            return default
        return float(v)
    except ValueError:
        return default


def to_int(v, default=None):
    try:
        if v is None or str(v).strip() == "":
            return default
        return int(v)
    except ValueError:
        return default


def parse_date(v):
    if not v:
        return None
    if isinstance(v, date):
        return v
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(v.strip(), fmt).date()
        except ValueError:
            continue
    return None


def parse_datetime(v):
    if not v:
        return None
    if isinstance(v, datetime):
        return v
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(v.strip(), fmt)
        except ValueError:
            continue
    return None


class Page:
    def __init__(self, items, page, per_page, total):
        self.items = items
        self.page = page
        self.per_page = per_page
        self.total = total

    @property
    def pages(self):
        return max(1, (self.total + self.per_page - 1) // self.per_page)

    @property
    def has_prev(self):
        return self.page > 1

    @property
    def has_next(self):
        return self.page < self.pages

    def iter_pages(self, window=2):
        last = 0
        for n in range(1, self.pages + 1):
            if n <= 1 or n > self.pages - 1 or abs(n - self.page) <= window:
                if last + 1 != n:
                    yield None
                yield n
                last = n


def paginate(query, search_fields=None, sort_fields=None, default_sort=None, per_page=None):
    """Apply ?q= search, ?sort=field&dir=asc|desc and ?page= to a SQLAlchemy select-able query."""
    q = (request.args.get("q") or "").strip()
    if q and search_fields:
        like = f"%{q}%"
        query = query.filter(or_(*[f.ilike(like) for f in search_fields]))
    sort = request.args.get("sort")
    direction = request.args.get("dir", "desc")
    if sort_fields and sort in sort_fields:
        col = sort_fields[sort]
        query = query.order_by(asc(col) if direction == "asc" else desc(col))
    elif default_sort is not None:
        query = query.order_by(default_sort)
    page = max(1, to_int(request.args.get("page"), 1))
    per_page = per_page or current_app.config["ITEMS_PER_PAGE"]
    total = query.order_by(None).count()
    items = query.limit(per_page).offset((page - 1) * per_page).all()
    return Page(items, page, per_page, total)


def client_ip():
    if request:
        fwd = request.headers.get("X-Forwarded-For")
        if fwd:
            return fwd.split(",")[0].strip()
        return request.remote_addr
    return None


def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in current_app.config["ALLOWED_UPLOAD_EXTENSIONS"]

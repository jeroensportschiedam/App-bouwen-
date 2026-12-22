"""Tijd: opslag in UTC (zonder tzinfo), regels en weergave in Nederlandse tijd."""
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Amsterdam")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_local(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc).astimezone(TZ)


def to_utc(dt: datetime) -> datetime:
    """Een datetime zonder tijdzone wordt gelezen als Nederlandse tijd."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def day_start(d: date) -> datetime:
    return to_utc(datetime.combine(d, time()))


def local_date(dt: datetime) -> date:
    return to_local(dt).date()


def add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    year, month = d.year + m // 12, m % 12 + 1
    return date(year, month, min(d.day, monthrange(year, month)[1]))


def period_start(anchor: date, interval: str, n: int) -> date:
    return anchor + timedelta(weeks=4 * n) if interval == "FOUR_WEEKS" else add_months(anchor, n)


def fmt(dt: datetime) -> str:
    dt = to_local(dt)
    days = ["ma", "di", "wo", "do", "vr", "za", "zo"]
    return f"{days[dt.weekday()]} {dt:%d-%m om %H:%M}"


def euro(cents: int) -> str:
    return f"€ {cents / 100:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")

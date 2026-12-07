import re
from datetime import date, datetime

DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d-%b-%Y", "%d %b %Y")


def parse_date(raw: str) -> str | None:
    """Accept the date styles Excel exports in India (2026-12-04, 04-12-2026, 04/12/2026, 4 Dec 2026).
    Returns ISO 'YYYY-MM-DD', or None if it can't be read."""
    raw = (raw or "").strip()
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(raw, f).date().isoformat()
        except ValueError:
            continue
    return None


def fmt_day(iso: str) -> str:
    """'2026-12-04' -> 'Fri 4 Dec'"""
    d = date.fromisoformat(iso)
    return f"{d:%a} {d.day} {d:%b}"


def normalize_phone(raw: str, country_code: str = "91") -> str:
    """Return digits-only international format, e.g. '9876543210' -> '919876543210'."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        digits = country_code + digits
    return digits


def normalize_roll(raw: str) -> str:
    return re.sub(r"\s+", "", raw or "").upper()


def fmt_num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def pct(part: float, whole: float) -> float:
    return round(part * 100 / whole, 1) if whole else 0.0

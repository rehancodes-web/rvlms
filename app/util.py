import re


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

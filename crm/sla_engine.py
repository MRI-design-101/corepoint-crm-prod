from datetime import datetime, date, timedelta


def get_rsa_public_holidays(year: int) -> set[date]:
    """Returns South African statutory public holidays (including Sunday-to-Monday rules)."""
    fixed = [
        date(year, 1, 1),    # New Year's Day
        date(year, 3, 21),   # Human Rights Day
        date(year, 4, 27),   # Freedom Day
        date(year, 5, 1),    # Workers' Day
        date(year, 6, 16),   # Youth Day
        date(year, 8, 9),    # National Women's Day
        date(year, 9, 24),   # Heritage Day
        date(year, 12, 16),  # Day of Reconciliation
        date(year, 12, 25),  # Christmas Day
        date(year, 12, 26),  # Day of Goodwill
    ]
    movable = {
        2026: [date(2026, 4, 3), date(2026, 4, 6)],
        2027: [date(2027, 3, 26), date(2027, 3, 29)],
        2028: [date(2028, 4, 14), date(2028, 4, 17)],
    }
    holidays = set(fixed + movable.get(year, []))
    observed = set()
    for h in holidays:
        if h.weekday() == 6:  # Sunday -> Monday observed under RSA Public Holidays Act
            observed.add(h + timedelta(days=1))
    return holidays | observed


def is_rsa_business_day(day: date) -> bool:
    if day.weekday() >= 5:
        return False
    return day not in get_rsa_public_holidays(day.year)


def calculate_n_plus_one_rsa(start_dt: datetime | None = None, business_days: int = 6) -> datetime:
    """Counts N RSA business days starting from the next business day (N+1 rule)."""
    current = (start_dt or datetime.now()).date()
    counted = 0
    while counted < business_days:
        current += timedelta(days=1)
        if is_rsa_business_day(current):
            counted += 1
    return datetime.combine(current, datetime.max.time().replace(microsecond=0))


def business_days_remaining(expiry_dt: datetime | None) -> int | None:
    """Returns signed RSA business days remaining until expiry (negative = overdue)."""
    if not expiry_dt:
        return None
    today = datetime.now().date()
    target = expiry_dt.date()
    if today == target:
        return 0
    step = 1 if target > today else -1
    days = 0
    cursor = today
    while cursor != target:
        cursor += timedelta(days=step)
        if is_rsa_business_day(cursor):
            days += step
    return days

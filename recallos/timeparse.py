"""Pull a time range such as "on Tuesday" or "2 days ago" out of a question."""

import re
from datetime import date, datetime, time, timedelta

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]
_DAY = "|".join(DAYS)
_MONTH = "|".join(MONTHS)
_PARTS = {"morning": (5, 12), "afternoon": (12, 18), "evening": (17, 24), "night": (18, 29)}
_PART = "|".join(_PARTS)
_NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
            "seven": 7, "a couple of": 2, "a few": 3}
_N = r"\d{1,4}|a couple of|a few|" + "|".join(k for k in _NUMBERS if " " not in k)


def _day(d: date, part: str | None = None) -> tuple[datetime, datetime]:
    start = datetime.combine(d, time())
    if part:
        first, last = _PARTS[part]
        return start + timedelta(hours=first), start + timedelta(hours=last)
    return start, datetime.combine(d + timedelta(days=1), time())


def _month(year: int, month: int) -> tuple[datetime, datetime]:
    return datetime(year, month, 1), datetime(year + month // 12, month % 12 + 1, 1)


def _count(text: str) -> int:
    return int(text) if text.isdigit() else _NUMBERS[text]


def _iso(m, now):
    return _day(date.fromisoformat(m[1]))


def _month_day(m, now):
    month, day = MONTHS.index(m["month"] or m["month2"]) + 1, int(m["day"] or m["day2"])
    d = date(int(m["year"] or now.year), month, day)
    if not m["year"] and d > now.date():
        d = d.replace(year=d.year - 1)
    return _day(d)


def _relative_day(m, now):
    return _day(now.date() - timedelta(days=m[1] == "yesterday"), m[2])


def _this_part(m, now):
    # Just after midnight, "tonight" began the day before.
    late = now.hour < 5 and m[0].endswith("night")
    return _day(now.date() - timedelta(days=late), m[1] or "night")


def _last_night(m, now):
    return _day(now.date() - timedelta(days=1), "night")


def _weekday(m, now):
    back = (now.weekday() - DAYS.index(m["wd"])) % 7
    if back == 0 and m["last"]:
        back = 7
    return _day(now.date() - timedelta(days=back), m["part"])


def _ago(m, now):
    n, unit = _count(m[1]), m[2]
    if unit == "day":
        return _day(now.date() - timedelta(days=n))
    if unit == "week":
        middle = now.date() - timedelta(weeks=n)
        return _day(middle - timedelta(days=3))[0], _day(middle + timedelta(days=3))[1]
    step = timedelta(**{unit + "s": n})
    return now - step * 1.5, now - step * 0.5


def _past(m, now):
    n = _count(m[1] or "one")
    return now - timedelta(**{m[2] + "s": n}), now


def _week(m, now):
    monday = now.date() - timedelta(days=now.weekday() + (7 if m[1] == "last" else 0))
    return _day(monday)[0], _day(monday + timedelta(days=6))[1]


def _this_month(m, now):
    first = now.date().replace(day=1)
    if m[1] == "last":
        first = (first - timedelta(days=1)).replace(day=1)
    return _month(first.year, first.month)


def _in_month(m, now):
    month = MONTHS.index(m[1]) + 1
    return _month(int(m[2]) if m[2] else now.year - (month > now.month), month)


_RULES = [(re.compile(rf"\b(?:{p})\b", re.I), f) for p, f in [
    (r"(?:on )?(\d{4}-\d{2}-\d{2})", _iso),
    (rf"(?:on )?(?:(?P<month>{_MONTH}) (?P<day>\d{{1,2}})(?:st|nd|rd|th)?"
     rf"|(?:the )?(?P<day2>\d{{1,2}})(?:st|nd|rd|th)? (?:of )?(?P<month2>{_MONTH}))"
     r"(?:,? (?P<year>\d{4}))?", _month_day),
    (rf"(today|yesterday)(?: ({_PART}))?", _relative_day),
    (r"last night", _last_night),
    (rf"this ({_PART})|tonight", _this_part),
    (rf"({_N}) (minute|hour|day|week)s? ago", _ago),
    (rf"(?:in |over |during )?the (?:last|past) (?:({_N}) )?(minute|hour|day|week)s?", _past),
    (rf"(?:on )?(?P<last>last )?(?:this )?(?P<wd>{_DAY})(?: (?P<part>{_PART}))?", _weekday),
    (r"(this|last) week", _week),
    (r"(this|last) month", _this_month),
    (rf"in ({_MONTH})(?: (\d{{4}}))?", _in_month),
]]


def extract(query: str, now: datetime | None = None) -> tuple[float | None, float | None, str]:
    """Return (start, end, query without the time phrase). Times are unix times or None."""
    now = now or datetime.now()
    for pattern, resolve in _RULES:
        match = pattern.search(query)
        if not match:
            continue
        # Resolvers compare against lower-case names.
        lowered = pattern.search(query.lower())
        try:
            start, end = resolve(lowered, now)
            rest = " ".join((query[: match.start()] + " " + query[match.end():]).split())
            return start.timestamp(), end.timestamp(), rest
        except (ValueError, OverflowError, OSError):  # e.g. "February 31"
            continue
    return None, None, query


def duration(text: str) -> float:
    """'15m', '2h' or '3d' in seconds."""
    match = re.fullmatch(r"(\d+)([mhd])", text.strip().lower())
    if not match:
        raise ValueError(f"not a duration: {text!r} (use for example 15m, 2h or 3d)")
    return int(match[1]) * {"m": 60, "h": 3600, "d": 86400}[match[2]]

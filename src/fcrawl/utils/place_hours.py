"""Interpret Serper weekly hours conservatively, in the place's local time."""

import re
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")
_DAY = 24 * 60
_WEEKDAYS = {}
for i, name in enumerate("monday tuesday wednesday thursday friday saturday sunday".split()):
    _WEEKDAYS[name] = _WEEKDAYS[name[:3]] = i
    for prefix in ("星期", "週", "周", "禮拜"):
        _WEEKDAYS[prefix + "一二三四五六日"[i]] = i
        if i == 6:
            _WEEKDAYS[prefix + "天"] = i

_CLOCK = re.compile(r"(上午|下午)?\s*([0-9]{1,2})(?::([0-5][0-9]))?\s*(am|pm)?")


def _clock(text: str) -> tuple[int, bool] | None:
    match = _CLOCK.fullmatch(text.strip())
    if not match:
        return None
    prefix, hour, minute, suffix = match.groups()
    h, m = int(hour), int(minute or 0)
    if prefix or suffix:
        if (prefix and suffix) or not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if prefix == "下午" or suffix == "pm" else 0)
    elif minute is None or h > 24 or (h == 24 and m):
        return None
    return h * 60 + m, bool(prefix or suffix)


def _intervals(raw: str) -> list[tuple[int, int]] | None:
    """Minutes relative to midnight; [] means closed, None means unparseable."""
    text = " ".join(unicodedata.normalize("NFKC", raw).casefold().split())
    if text in ("休息", "closed"):
        return []
    if text in ("24 小時營業", "24小時營業", "open 24 hours"):
        return [(0, _DAY)]

    spans = []
    for part in re.split("[,、]", text):
        pair = re.split("[-‐‑‒–—−~]", part)
        if len(pair) != 2:
            return None
        left, right = map(_clock, pair)
        # A single AM/PM marker can't disambiguate the other endpoint.
        if not left or not right or left[1] != right[1]:
            return None
        start, end = left[0], right[0]
        if start == end or start == _DAY:
            return None
        spans.append((start, end if end > start else end + _DAY))
    return sorted(spans)


def _in_taiwan(row: dict) -> bool:
    # The main island is isolated by sea. Offshore counties near the mainland
    # require corroborating address data; neither query language nor gl suffices.
    lat, lng = row["latitude"], row["longitude"]
    if 21.85 <= lat <= 25.32 and 120.0 <= lng <= 122.01:
        return True
    address = row.get("address")
    return isinstance(address, str) and (
        ("澎湖縣" in address and 23.15 <= lat <= 23.85 and 119.25 <= lng <= 119.8)
        or ("金門縣" in address and 24.35 <= lat <= 24.55 and 118.1 <= lng <= 118.5)
        or ("連江縣" in address and 25.9 <= lat <= 26.4 and 119.9 <= lng <= 120.55)
    )


def hours(row: dict, now: datetime) -> dict:
    """Evaluate at a single Taipei instant. Never forecast through a gap in the data."""
    result = {"state": "unknown", "basis": None, "todayRaw": None, "closesAt": None, "nextOpensAt": None}
    table = row.get("openingHours")
    if not isinstance(table, dict) or not table:
        return result

    weekly: dict[int, str | None] = {}
    dates: dict[str, str | None] = {}
    warning = False
    for key, value in table.items():
        key = unicodedata.normalize("NFKC", str(key)).casefold().strip()
        weekday = _WEEKDAYS.get("".join(key.split()))
        raw = value if isinstance(value, str) else None
        if weekday is not None:
            weekly[weekday] = raw if weekday not in weekly else None
        elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", key):
            dates[key] = raw if key not in dates else None
        else:
            # Includes holiday notices and temporary changes without a date.
            warning = True

    def on_day(offset: int) -> str | None:
        day = now.date() + timedelta(days=offset)
        return dates.get(day.isoformat(), weekly.get(day.weekday()))

    if warning or not _in_taiwan(row):
        return result
    result["todayRaw"] = on_day(0)
    result["basis"] = "date" if now.date().isoformat() in dates else "weekly"
    today = _intervals(result["todayRaw"] or "")
    if today is None:
        return result
    yesterday = _intervals(on_day(-1) or "")
    minute = now.hour * 60 + now.minute
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

    def at(minutes: int) -> str:
        return (midnight + timedelta(minutes=minutes)).isoformat()

    # A known opening today is evidence even without yesterday. A gap isn't
    # evidence of closure if an unknown overnight shift could still be active.
    carry = max((stop - _DAY for _, stop in yesterday or []), default=0)
    end = max((stop for start, stop in today if start <= minute), default=0)
    end = max(carry, end)
    if end <= minute:
        if yesterday is None:
            return result
        result["state"] = "closed"
        for offset in range(8):
            spans = today if not offset else _intervals(on_day(offset) or "")
            if spans is None:
                break
            for start, _ in spans:
                opening = offset * _DAY + start
                if minute < opening <= minute + 7 * _DAY:
                    result["nextOpensAt"] = at(opening)
                    return result
        return result

    # Merge adjoining shifts, including a run of 24-hour days. Don't invent a
    # midnight closing for a 24-hour schedule when tomorrow is missing.
    result["state"] = "open"
    for offset in range(8):
        spans = today if not offset else _intervals(on_day(offset) or "")
        if spans is None:
            if end > offset * _DAY or (offset == 1 and today != [(0, _DAY)]):
                result["closesAt"] = at(end)
            break
        for start, stop in spans:
            if offset * _DAY + start > end:
                result["closesAt"] = at(end)
                return result
            end = max(end, offset * _DAY + stop)
        if end < (offset + 1) * _DAY:
            result["closesAt"] = at(end)
            break
    return result

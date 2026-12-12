"""Offline place selection, distance ranking and destination links."""

import math
import re
import unicodedata
from datetime import datetime
from urllib.parse import urlencode

from .place_hours import TAIPEI, hours, in_taiwan


def _text(value: object) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None


def _normal(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("臺", "台").replace("号", "號")
    return "".join(text.split()).replace("號號", "號")


def _address(text: str) -> str:
    return re.sub(r"^(?:[0-9]{3,6})?(?:台灣|台湾|taiwan)?", "", _normal(text))


def _distance(lat: float, lng: float, row: dict) -> float:
    """Great-circle metres. Keep full precision until presentation."""
    a, b = math.radians(lat), math.radians(row["latitude"])
    d = math.radians(row["longitude"] - lng)
    h = math.sin((a - b) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(d / 2) ** 2
    return 12_742_000 * math.asin(min(1.0, math.sqrt(h)))


def _place_id(row: dict) -> str | None:
    pid = _text(row.get("placeId"))
    return pid if pid and re.fullmatch(r"[a-zA-Z0-9_-]+", pid) else None


def _number(value: object, low: int, high: int) -> bool:
    return type(value) in (int, float) and low <= value <= high


def _unique(rows: list[dict]) -> list[dict]:
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Invalid places list")
    unique = []
    ids = set()
    nearby = {}
    for row in rows:
        name = _text(row.get("title"))
        lat, lng = row.get("latitude"), row.get("longitude")
        if not name or not _number(lat, -90, 90) or not _number(lng, -180, 180):
            continue
        pid = _place_id(row)
        cid = row.get("cid")
        cid = str(cid) if type(cid) is int else _text(cid)
        if pid or cid:
            key = ("placeId", pid) if pid else ("cid", cid)
            if key in ids:
                continue
            ids.add(key)
        else:
            address = _address(_text(row.get("address")) or "")
            group = nearby.setdefault((_normal(name), address), [])
            # Without a street address only collapse identical pins.
            if any(_distance(lat, lng, other) <= (30 if address else 0) for other in group):
                continue
            group.append(row)
        unique.append(row)
    if rows and not unique:
        raise ValueError("No usable places in upstream list")
    return unique


def _matches(query: str, row: dict) -> bool:
    title = _normal(row["title"])
    if "號" in query:
        # Compare the entire civic address, not a substring of the house number.
        # Maps may insert a village between the supplied district and street.
        query = _address(query)
        address = _address(_text(row.get("address")) or "")
        if not re.fullmatch(r".+[縣市].+(?:[街路]|大道)[^號]*[0-9]號(?:之[0-9]+)?", query):
            return False
        if address == query:
            return True
        district = re.match(r".+?[縣市].+?[區鄉鎮市]", query)
        if district and address.startswith(district[0]):
            street = query[district.end():]
            remainder = address[district.end():]
            return bool(re.fullmatch(r"[^街路巷弄號]{1,5}[里村]" + re.escape(street), remainder))
        return False
    if re.search(r"(?:[街路段巷弄]|大道)[0-9]*$", query):
        return False
    kind = _normal(_text(row.get("type")) or "")
    if query.endswith("站"):
        if re.search(r"公車|巴士|客運|bus", kind):
            return False
        if re.search(r"高鐵|高速鐵路|hsr", kind) and "高鐵" not in query:
            return False
        if query == title + "站" and kind in ("地鐵站", "捷運站", "火車站", "subwaystation", "trainstation"):
            return True
        return title.replace("火車站", "車站") == query.replace("火車站", "車站")
    return title == query


def anchors(query: str, rows: list[dict]) -> tuple[dict | None, list[dict]]:
    """Only a unique match across the *whole* page can authorize a second query."""
    query = _normal(query)
    matches, others = [], []
    stations = {}
    for row in _unique(rows):
        address = _text(row.get("address"))
        option = {
            "name": row["title"].strip(),
            "address": address,
            "lat": row["latitude"],
            "lng": row["longitude"],
        }
        # Even gl=tw can return only New York for 中央公園. Never silently
        # authorize an overseas lookup based on the translated name alone.
        if not in_taiwan(row) or not _matches(query, row):
            others.append(option)
            continue
        if query.endswith("站") and address:
            # A railway station may have multiple Maps IDs at one address.
            key = (_normal(option["name"]).replace("火車站", "車站"), _address(address))
            pins = stations.setdefault(key, [])
            if any(_distance(option["lat"], option["lng"], pin) <= 100 for pin in pins):
                continue
            pins.append(row)
        matches.append(option)
    return (matches[0] if len(matches) == 1 else None), (matches + others)[:5]


def _result(row: dict, distance: float, now: datetime) -> dict:
    params = {"api": "1", "destination": f"{row['latitude']},{row['longitude']}"}
    pid = _place_id(row)
    if pid:
        params["destination_place_id"] = pid
    rating, count = row.get("rating"), row.get("ratingCount")
    return {
        "name": row["title"].strip(),
        "address": _text(row.get("address")),
        "phone": _text(row.get("phoneNumber")),
        "distanceM": round(distance),
        "rating": rating if _number(rating, 0, 5) else None,
        "ratingCount": count if type(count) is int and count >= 0 else None,
        "hours": hours(row, now),
        "directionsUrl": "https://www.google.com/maps/dir/?" + urlencode(params),
        "placeId": pid,
        "type": _text(row.get("type")),
        "website": _text(row.get("website")),
    }


def listing(
    rows: list[dict],
    lat: float,
    lng: float,
    *,
    open_now: bool,
    sort: str,
    radius_m: int | None,
    limit: int,
    accuracy_m: float | None,
    now: datetime | None = None,
) -> dict:
    """Rank one page. A naive test clock denotes Taipei wall time, never host time."""
    now = now or datetime.now(TAIPEI)
    local = now.replace(tzinfo=TAIPEI) if now.tzinfo is None else now.astimezone(TAIPEI)
    unique = _unique(rows)
    eligible = []
    for row in unique:
        distance = _distance(lat, lng, row)
        if radius_m is None or distance <= radius_m:
            eligible.append((distance, _result(row, distance, local)))
    eligible.sort(key=lambda pair: pair[0])
    unknown = [item for _, item in eligible if item["hours"]["state"] == "unknown"]
    warnings = []
    if any(item["hours"]["basis"] == "weekly" for _, item in eligible):
        warnings.append("weekly_hours_only")

    ranked = [(d, item) for d, item in eligible if not open_now or item["hours"]["state"] == "open"]
    if accuracy_m and any(b[0] - a[0] < 2 * accuracy_m for a, b in zip(ranked, ranked[1:])):
        warnings.append("similar_distances")
    results = [item for _, item in ranked]
    if sort == "rating":
        # Stable sort preserves full-precision distance as the final tie-breaker.
        results.sort(
            key=lambda r: (r["rating"] if r["rating"] is not None else -1, r["ratingCount"] or 0),
            reverse=True,
        )
    upcoming = []
    if open_now:
        upcoming = [item for _, item in eligible if item["hours"]["nextOpensAt"]]
        upcoming.sort(key=lambda item: item["hours"]["nextOpensAt"])
    output = {
        "status": "ok" if results else "empty",
        "asOf": local.isoformat(timespec="seconds"),
        "timeZone": TAIPEI.key,
        "counts": {
            "received": len(rows),
            "eligible": len(eligible),
            "unknownHours": len(unknown),
            "skipped": len(rows) - len(unique),
        },
        "results": results[:limit],
        "unknown": unknown[:2] if open_now else [],
        "opensNext": upcoming[:2],
        "warnings": warnings,
    }
    if not results:
        if not rows:
            output["reason"] = "no_results"
        elif not eligible:
            output["reason"] = "outside_radius"
        else:
            output["reason"] = "no_confirmed_open"
    return output

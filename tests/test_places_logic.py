"""Pure /maps fixtures. No gateway, host time zone, or device location required."""

from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from fcrawl.utils.places import anchors, listing


SATURDAY = datetime(2026, 12, 12, 12)


def place(title="示例店", latitude=24.0, longitude=120.7, **fields):
    return {"title": title, "latitude": latitude, "longitude": longitude, **fields}


def page(rows, **options):
    args = dict(open_now=False, sort="distance", radius_m=None, limit=20, accuracy_m=None, now=SATURDAY)
    return listing(rows, 24.0, 120.7, **(args | options))


def schedule(table, now=SATURDAY, **fields):
    return page([place(openingHours=table, **fields)], now=now)["results"][0]["hours"]


def test_station_exact_rail_match_among_bus_stops_hsr_and_duplicate_ids():
    station = place("臺中火車站", 24.13745, 120.68762, address="臺中市中區臺灣大道一段1號", placeId="rail")
    rows = [
        place("台中", type="高速鐵路車站"),
        place("台中車站", type="公車站"),
        place("台中車站(民族路口)"),
        place("臺中車站東出口"),
        place("高鐵台中站"),
        station,
        dict(station, placeId="duplicate", latitude=24.1376),
    ]
    selected, options = anchors("台中車站", rows)
    assert selected == options[0] == {
        "name": "臺中火車站", "address": station["address"], "lat": 24.13745, "lng": 120.68762,
    }
    assert len(options) == 5
    assert anchors("台中車站", rows[:5])[0] is None
    assert anchors("台中車站", [station, dict(station, placeId="far", latitude=24.3)])[0] is None


def test_short_subway_name_needs_station_type_and_all_options_count_for_ambiguity():
    metro = place("中山", type="地鐵站", address="甲市")
    assert anchors("中山站", [metro])[0]["name"] == "中山"
    assert anchors("中山站", [place("中山", type="商店")])[0] is None
    rows = [metro, *(place(f"中山站出口{i}") for i in range(6)), dict(metro, address="乙市")]
    selected, options = anchors("中山站", rows)
    assert selected is None
    assert [item["address"] for item in options[:2]] == ["甲市", "乙市"]
    assert anchors("中山站", []) == (None, [])


@pytest.mark.parametrize("name", ["228和平公園", "台灣博物館"])
def test_landmark_prefix_is_not_a_postcode_or_country(name):
    selected, _ = anchors(name, [place(name), place(name.removeprefix("228").removeprefix("台灣"))])
    assert selected["name"] == name


def test_public_address_matches_postcode_village_and_repeated_number_suffix_only():
    query = "臺中市西屯區臺灣大道三段99號"
    returned = "407台灣臺中市西屯區惠來里臺灣大道三段99号號"
    selected, _ = anchors(query, [place(returned, address=returned)])
    assert selected["address"] == returned
    for wrong in ("199號", "99號之1", "", "99巷1號"):
        assert anchors(query, [place(query, address=query.replace("99號", wrong))])[0] is None
    for wrong in (query.replace("臺中市", "臺北市"), query.replace("三段", "二段")):
        assert anchors(query, [place(query, address=wrong)])[0] is None
    street = query.removesuffix("99號")
    assert anchors(street, [place(street, address=street)])[0] is None


@pytest.mark.parametrize("bad", [None, {}, "[]", [None], [{}], [place(latitude=True)], [place(longitude=181)]])
def test_malformed_page_is_not_a_successful_empty_search(bad):
    with pytest.raises(ValueError):
        page(bad)
    with pytest.raises(ValueError):
        anchors("地標", bad)


def test_coordinate_skips_and_dedupe_do_not_collapse_branches_or_lose_large_cids():
    store = place("Ａ 台灣", address="臺中市示例路１號")
    rows = [
        place(latitude=float("nan"), placeId="p"), place(longitude=float("inf")), place(latitude=-91),
        place("甲", placeId="p", cid="1"), place("甲副本", placeId="p", cid="2"),
        place("乙", placeId="q", cid="1"),
        place("丙", cid=9999999999999999999), place("丙副本", cid="9999999999999999999"),
        place("丁", cid="10000000000000000000"),
        store, place("a臺灣", 24.00005, address="台中市示例路1號"),
        dict(store, latitude=24.01), dict(store, address="臺中市示例路２號"),
    ]
    data = page(rows)
    assert data["counts"] == {"received": 13, "eligible": 7, "skipped": 6, "unknownHours": 7}
    assert [r["name"] for r in data["results"]] == ["甲", "乙", "丙", "丁", "Ａ 台灣", "Ａ 台灣", "Ａ 台灣"]


def test_directions_encode_destination_only_and_keep_phone():
    data = page([place("甲", 24.1401, 120.6801, phoneNumber="04-0000-0000", placeId="ChIJ_abc-def",
                       website="https://example.org/?origin=do-not-use"),
                 place("乙", 24.15, placeId="fake&origin=bad")])
    first, second = data["results"]
    assert first["phone"] == "04-0000-0000"
    url = urlsplit(first["directionsUrl"])
    assert (url.scheme, url.netloc, url.path) == ("https", "www.google.com", "/maps/dir/")
    assert "%2C" in url.query
    assert parse_qs(url.query) == {
        "api": ["1"], "destination": ["24.1401,120.6801"], "destination_place_id": ["ChIJ_abc-def"],
    }
    assert parse_qs(urlsplit(second["directionsUrl"]).query) == {"api": ["1"], "destination": ["24.15,120.7"]}


def test_haversine_before_rounding_radius_limit_and_accuracy():
    rows = [place("遠", 24.001003), place("近", 24.001)]
    data = page(rows, limit=1, accuracy_m=50)
    assert data["results"][0]["name"] == "近"
    assert data["results"][0]["distanceM"] == 111
    assert "similar_distances" in data["warnings"]
    assert page(rows, radius_m=111)["reason"] == "outside_radius"
    assert page([])["reason"] == "no_results"


def test_rating_count_distance_then_limit_missing_scores_last():
    rows = [place("缺分", ratingCount=999), place("甲", 24.001, rating=4.6, ratingCount=1),
            place("乙", 24.003, rating=4.6, ratingCount=30), place("丙", 24.002, rating=4.6, ratingCount=30),
            place("丁", 24.004, rating=4.8)]
    assert [item["name"] for item in page(rows, sort="rating")["results"]] == ["丁", "丙", "乙", "甲", "缺分"]
    assert page(rows, sort="rating", limit=1)["results"][0]["name"] == "丁"


def test_open_filter_uses_whole_page_and_separates_nearest_unknown_and_next_two():
    rows = [place("不明一", 24.003), place("不明二", 24.001), place("不明三", 24.002)]
    for i, hour in enumerate([16, 13, 14]):
        rows.append(place(str(hour), 24.001 + i / 1000, openingHours={"Fri": "Closed", "Sat": f"{hour}:00–17:00"}))
    data = page(rows, open_now=True, limit=1)
    assert data["status"] == "empty" and data["reason"] == "no_confirmed_open"
    assert data["results"] == [] and data["counts"]["unknownHours"] == 3
    assert [r["name"] for r in data["unknown"]] == ["不明二", "不明三"]
    assert [r["name"] for r in data["opensNext"]] == ["13", "14"]
    rows.append(place("有開", 24.01, openingHours={"星期六": "11:30–14:30, 17:00–22:00"}))
    data = page(rows, open_now=True, limit=1)
    assert data["status"] == "ok" and data["results"][0]["name"] == "有開"
    assert "weekly_hours_only" in data["warnings"]


@pytest.mark.parametrize("time,state,close,reopen", [
    ("11:59", "open", "12:00", None), ("12:00", "closed", None, "14:30"),
    ("14:30", "open", "17:30", None), ("17:30", "closed", None, None),
])
def test_lunch_boundaries_and_original_text(time, state, close, reopen):
    raw = "０８：３０–１２：００， 14:30—17:30"
    result = schedule({"星期五": "休息", "週六": raw}, datetime.fromisoformat(f"2026-12-12T{time}"))
    assert result == {
        "state": state, "todayRaw": raw, "basis": "weekly",
        "closesAt": close and f"2026-12-12T{close}:00+08:00",
        "nextOpensAt": reopen and f"2026-12-12T{reopen}:00+08:00",
    }


def test_local_day_in_taipei_and_sunday_to_monday_overnight_even_on_closed_day():
    now = datetime(2026, 12, 13, 17, tzinfo=timezone.utc)
    table = {"Sunday": "6:00 PM – 2:00 AM", "Monday": "Closed"}
    data = page([place(openingHours=table)], now=now)
    assert data["asOf"] == "2026-12-14T01:00:00+08:00" and data["timeZone"] == "Asia/Taipei"
    result = data["results"][0]["hours"]
    assert result["state"] == "open" and result["closesAt"] == "2026-12-14T02:00:00+08:00"
    assert schedule(table, now.replace(hour=18))["state"] == "closed"
    assert schedule({"星期五": "18:00–02:00", "星期六": "休息"}, SATURDAY.replace(hour=1))["state"] == "open"


@pytest.mark.parametrize("raw", ["24 小時營業", "Open 24 hours", "12 AM - 1 PM", "上午9:00–下午5:30"])
def test_positive_evidence_does_not_require_yesterdays_hours(raw):
    assert schedule({"Saturday": raw})["state"] == "open"


@pytest.mark.parametrize("raw", ["00:00–00:00", "24:01–25:00", "9:00-5:00 PM", "09:00-13:00, ?",
                                 "09:00-13:00 (假日營業時間可能不同)", "Open 24 hours temporarily closed", None])
def test_ambiguous_partial_or_annotated_time_is_not_open_or_closed(raw):
    result = schedule({"Fri": "Closed", "Saturday": raw})
    assert result["state"] == "unknown" and result["todayRaw"] == raw
    assert result["closesAt"] is None and result["nextOpensAt"] is None


def test_missing_days_warnings_unknown_timezone_and_explicit_exception():
    weekly = {"Fri": "Closed", "Sat": "09:00-17:00"}
    assert schedule({"Sat": "休息"})["state"] == "unknown"
    assert schedule({"Fri": "休息"})["state"] == "unknown"
    assert schedule(weekly, latitude=35.7, longitude=139.7)["state"] == "unknown"
    assert schedule(weekly, latitude=34.1, longitude=-118.4)["todayRaw"] is None
    assert schedule(weekly | {"holiday": "Hours may differ"})["state"] == "unknown"
    assert schedule(weekly | {"2026-12-12": "Closed"})["state"] == "closed"
    assert schedule(weekly | {"2026-12-12": "?"})["state"] == "unknown"


def test_forecast_stops_at_unknown_day_and_never_invents_a_midnight_closing():
    table = {"Fri": "Closed", "Sat": "08:00–10:00", "Mon": "09:00–13:00"}
    assert schedule(table)["nextOpensAt"] is None
    assert schedule(table | {"Sun": "Closed"})["nextOpensAt"] == "2026-12-14T09:00:00+08:00"
    days = "Mon Tue Wed Thu Fri Sat Sun".split()
    assert schedule(dict.fromkeys(days, "Open 24 hours"))["closesAt"] is None
    assert schedule({"Sat": "09:00–24:00"})["closesAt"] == "2026-12-13T00:00:00+08:00"
    assert schedule({"Sat": "10:00–01:00", "Sun": "00:30–02:00"})["closesAt"] == "2026-12-13T02:00:00+08:00"
    week = dict.fromkeys(days, "Closed") | {"Sat": "08:00–10:00"}
    assert schedule(week)["nextOpensAt"] == "2026-12-19T08:00:00+08:00"

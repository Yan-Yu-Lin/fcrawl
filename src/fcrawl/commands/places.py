"""One page of nearby places. No persistent cache, origin or previous results."""

from __future__ import annotations

import asyncio
import json
import math
import re
import sys
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import click
import httpx

from ..utils.config import gateway_headers, gateway_url
from ..utils.location import TRUSTED_GATEWAY, LocationError, here
from ..utils.places import anchors, listing


class PlacesError(Exception):
    def __init__(self, code: str, message: str, retry: int | None = None):
        super().__init__(message)
        self.code = code
        self.retry = retry


def _credentials() -> dict:
    # A checkout's .fcrawlrc must never select the recipient of a location fix.
    try:
        cfg = json.loads((Path.home() / ".fcrawlrc").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        cfg = None
    if not isinstance(cfg, dict) or not cfg.get("gateway_token"):
        raise PlacesError("gateway_required", "請先在 ~/.fcrawlrc 設定 family gateway 和 token。")
    if cfg.get("api_url") not in (TRUSTED_GATEWAY, TRUSTED_GATEWAY + "/"):
        raise PlacesError("untrusted_gateway", f"附近搜尋僅接受 ~/.fcrawlrc 裡的 {TRUSTED_GATEWAY}。")
    token = cfg["gateway_token"]
    if not isinstance(token, str) or not re.fullmatch(r"fgw_[A-Za-z0-9_-]+", token):
        raise PlacesError("bad_token", "請檢查 ~/.fcrawlrc 的 gateway_token。")
    return cfg


_ERRORS = {
    "bad_token": "請檢查 ~/.fcrawlrc 的 gateway_token。",
    "places_not_enabled": "這個 token 尚未開通 places，請聯絡 gateway 管理員。",
    "places_price_changed": "地圖查詢單價異常，已暫停；請聯絡 gateway 管理員對帳。",
    "personal_quota": "今天的 Serper 配額不足，台灣時間午夜重設。",
    "token_busy": "這個 token 正忙，請稍後再試。",
    "pool_busy": "地圖服務暫時忙碌，請稍後再試。",
    "pool_exhausted": "地圖服務目前無法使用，請聯絡 gateway 管理員。",
    "bad_request": "請檢查地點或查詢內容。",
    "upstream_error": "地圖服務查詢失敗，請勿自動重試。",
    "not_supported": "gateway 尚未支援 places，請先更新 gateway 與 nginx。",
}


def _cost(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 3 else None


async def _post(cfg: dict, body: dict) -> httpx.Response:
    async with asyncio.timeout(20):
        async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=20) as client:
            return await client.post(gateway_url(cfg) + "/gw/places", json=body, headers=gateway_headers(cfg))


@dataclass
class Search:
    cfg: dict
    credits: int = 0
    pending: bool = False
    estimated: bool = False

    def charge(self, amount: object, estimated: bool = False) -> None:
        cost = _cost(amount)
        if cost is not None:
            self.credits += cost
            self.pending = False
            self.estimated |= estimated

    def fetch(self, body: dict) -> tuple[list, str]:
        self.pending = True
        try:
            response = asyncio.run(_post(self.cfg, body))
        except (httpx.HTTPError, TimeoutError):
            raise PlacesError("gateway_unreachable", "無法取得 gateway 回覆，費用未確認，請勿自動重試。") from None
        try:
            data = response.json()
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            data = {}
        if response.status_code != 200:
            code = data.get("code")
            if response.status_code in (404, 405, 501):
                code = "not_supported"
            if not isinstance(code, str) or code not in _ERRORS:
                code = "gateway_error"
            detail = data.get("details")
            if isinstance(detail, dict):
                self.charge(detail.get("creditsUsed"), detail.get("estimated") is True)
            if self.pending and response.status_code in (400, 401, 403, 404, 405, 413, 429, 501):
                self.charge(0)
            retry = response.headers.get("Retry-After", "")
            seconds = int(retry) if re.fullmatch(r"[0-9]{1,8}", retry) else None
            raise PlacesError(code, _ERRORS.get(code, "gateway 查詢失敗，請勿自動重試。"), seconds)
        gw = data.get("gw")
        if (not isinstance(gw, dict) or gw.get("gwType") != "places"
                or gw.get("gwProvider") != "serper" or gw.get("gwCached") is not False):
            raise PlacesError("not_supported", _ERRORS["not_supported"])
        self.charge(gw.get("gwCreditsUsed"), gw.get("estimated") is True)
        rows = data.get("places")
        if self.pending or not isinstance(rows, list) or not isinstance(gw.get("gwFetchedAt"), str):
            raise PlacesError("invalid_response", "地圖服務回傳的格式不正確，請勿自動重試。")
        return rows, gw["gwFetchedAt"]


def _query(text: str) -> str:
    text = text.strip()
    if (not 1 <= len(text) <= 200 or text.lower().startswith(("http://", "https://"))
            or any(unicodedata.category(c) in ("Cc", "Cs") for c in text)):
        raise PlacesError("bad_request", "請提供店名、類別或地標（1–200 字，不接受網址或控制字元）。")
    return text


def _coordinates(text: str) -> tuple[float, float] | None:
    # Do not forward a malformed coordinate pair as an address.
    pair = unicodedata.normalize("NFKC", text)
    parts = pair.split(",")
    try:
        if len(parts) != 2:
            raise ValueError
        lat, lng = (float(p.strip()) for p in parts)
    except ValueError:
        numeric = re.fullmatch(r"[-+.,;\d\s°eE]+", pair)
        partial = re.match(r"^(?:[+-]?\d+(?:\.\d*)?|[+-]?(?:nan|inf))\s*,", pair, re.I)
        # Never let a pasted pin with units, parentheses or compass labels fall
        # through to a full-precision paid text lookup.
        pin = re.search(r"\d+\.\d{3,}|\d\s*[°′″]|\d+\s*[,;]\s*[-+]?\d+", pair)
        if not numeric and not partial and not pin:
            return None
    else:
        if -90 <= lat <= 90 and -180 <= lng <= 180:
            return lat, lng
    raise PlacesError("invalid_coordinates", "請用 lat,lng：緯度 ±90、經度 ±180，例如 24.137,120.687。")


def _safe(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Zl", "Zp"))


def _public_options(candidates: list[dict]) -> list[dict]:
    return [{**c, "lat": round(c["lat"], 3), "lng": round(c["lng"], 3)} for c in candidates]


def _options(candidates: list[dict]) -> None:
    for index, item in enumerate(candidates, 1):
        click.echo(_safe(f"{index}. {item['name']}　{item['address'] or ''}　--near {item['lat']},{item['lng']}"))


def _run(search: Search, query: str, near: str | None, interactive: bool, **filters) -> dict:
    accuracy = None
    if near is None:
        fix = here()
        lat, lng = fix["lat"], fix["lng"]
        if fix["source"] == "fixed":
            origin = {"source": "fixed"}
        else:
            accuracy = fix["horizontalAccuracyM"]
            origin = {"source": "mac", "accuracyM": math.ceil(accuracy)}
    else:
        near = _query(sys.stdin.readline(2048) if near == "-" else near)
        pair = _coordinates(near)
        if pair is not None:
            lat, lng = pair
            origin = {"source": "coordinates"}
        else:
            address = bool(re.search(r"[號号]|\d+\s*(?:街|路|巷|弄)", near))
            if address:
                click.echo("門牌會送到 gateway 和 Serper；建議改用附近的公共地標。", err=True)
            rows, fetched = search.fetch({"mode": "anchor", "q": near})
            selected, candidates = anchors(near, rows)
            if not candidates and not selected:
                return {"status": "empty", "reason": "anchor_not_found", "results": [], "fetchedAt": fetched}
            if address and not selected:
                return {"status": "empty", "reason": "anchor_not_found", "results": [], "fetchedAt": fetched}
            if not selected and interactive:
                _options(_public_options(candidates))
                choice = click.prompt("選擇起點後再花 3 點查附近（0 取消）", type=click.IntRange(0, len(candidates)), default=0)
                if not choice:
                    raise PlacesError("cancelled", "已取消，未查附近店家。")
                selected = candidates[choice - 1]
            if not selected:
                return {"status": "choose_anchor", "candidates": _public_options(candidates), "fetchedAt": fetched}
            lat, lng = selected["lat"], selected["lng"]
            origin = {"source": "address"} if address else {"source": "landmark", "name": selected["name"]}
    rows, fetched = search.fetch({"mode": "nearby", "q": query, "lat": round(lat, 3), "lng": round(lng, 3)})
    page = listing(rows, lat, lng, accuracy_m=accuracy, **filters)
    return {**page, "origin": origin, "fetchedAt": fetched}


_EMPTY = {
    "no_results": "這一頁沒有找到店家。",
    "outside_radius": "這一頁的店家都在指定範圍外。",
    "no_confirmed_open": "這一頁沒有能確認目前表定營業的店家。",
    "anchor_not_found": "找不到符合的起點，請改用完整地標或 --near lat,lng。",
}


def _hours(hours: dict, day: str) -> str:
    state = hours["state"]
    text = {"open": "表定營業中", "closed": "表定休息", "unknown": "時間不明"}[state]
    when = hours.get("closesAt" if state == "open" else "nextOpensAt")
    if when:
        stamp = datetime.fromisoformat(when).strftime("%H:%M" if when[:10] == day else "%m/%d %H:%M")
        text += f"，到 {stamp}" if state == "open" else f"，{stamp} 再開"
    elif hours.get("todayRaw"):
        text += f"（{hours['todayRaw']}）"
    return text


def _display(page: dict) -> None:
    if page["status"] == "choose_anchor":
        click.echo("請先確認起點，再用下列 --near 座標查詢：")
        _options(page["candidates"])
        return
    if "origin" in page:
        origin = page["origin"]
        if origin["source"] == "mac":
            label = "Mac 約略定位" if origin["accuracyM"] > 100 else "Mac 定位"
            label += f"（精度約 {origin['accuracyM']} m）"
        elif origin["source"] == "fixed":
            label = "這台電腦的固定位置"
        elif origin["source"] == "landmark":
            label = origin["name"]
        elif origin["source"] == "address":
            label = "指定地址"
        else:
            label = "指定座標"
        click.echo(_safe(f"{label}｜台灣 {page['asOf'][11:16]}｜直線距離｜本頁符合範圍 {page['counts']['eligible']} 家"))
    if page["status"] == "empty":
        click.echo(_EMPTY[page["reason"]])
    for group, prefix in (("results", ""), ("opensNext", "下次開門"), ("unknown", "時間不明")):
        for index, item in enumerate(page.get(group, []), 1):
            hours = _hours(item["hours"], page["asOf"][:10])
            rating = f"　評分 {item['rating']}" if item.get("rating") is not None else ""
            phone = f"　電話 {item['phone']}" if item.get("phone") else ""
            click.echo(_safe(f"{prefix}{index}. {item['name']}　約 {item['distanceM']} m　{hours}{phone}{rating}"))
            if item["address"]:
                click.echo(_safe(f"   {item['address']}"))
            click.echo(_safe(f"   導航：{item['directionsUrl']}"))
    if "similar_distances" in page.get("warnings", []):
        click.echo("距離差異可能落在定位誤差內。", err=True)
    if "origin" in page:
        click.echo("僅供參考，假日或臨時異動請先電話確認；表定營業不保證能掛號。", err=True)


class PlacesCommand(click.Command):
    """Keep the JSON contract even when Click rejects options before the callback."""

    def parse_args(self, ctx, args):
        as_json = "--json" in args
        try:
            for option, value in zip(args, args[1:]):
                if option == "--near" and (value.startswith("--") or value in ("-l", "-h")):
                    raise click.UsageError("--near needs a landmark or lat,lng")
            return super().parse_args(ctx, args)
        except click.UsageError:
            if not as_json:
                raise
            click.echo(json.dumps({"schemaVersion": 1, "status": "error", "code": "bad_request",
                                   "message": "Check fcrawl places --help.", "creditsUsed": 0}))
            ctx.exit(2)


@click.command(cls=PlacesCommand)
@click.argument("query")
@click.option("--near", help="Landmark, lat,lng or - for stdin. Never reads this computer's own location.")
@click.option("--open-now", is_flag=True, help="Show scheduled open places; list unknown hours separately.")
@click.option("--sort", type=click.Choice(["distance", "rating"]), default="distance", show_default=True)
@click.option("--radius-m", type=click.IntRange(min=1), help="Straight-line radius in metres.")
@click.option("-l", "--limit", type=click.IntRange(1, 20), default=5, show_default=True)
@click.option("--json", "as_json", is_flag=True, help="Single JSON document; never prompt for a landmark.")
def places(query, near, as_json, **filters):
    """Find places near this computer (setup location) or --near a landmark/coordinates.

    Without --near: a fixed position if one was set (setup location --fixed), else one
    Mac fix. One page costs 3 Serper credits. A landmark lookup costs 3 more; if unambiguous,
    both steps run automatically. No cache. Sends search words and rounded location
    to the family gateway and Serper. Use public landmarks instead of private addresses.
    """
    search = Search({})
    result: dict
    try:
        query = _query(query)
        search.cfg = _credentials()
        result = _run(search, query, near, not as_json and sys.stdin.isatty() and sys.stdout.isatty(), **filters)
    except (PlacesError, LocationError) as exc:
        result = {"status": "error", "code": exc.code, "message": str(exc)}
        if isinstance(exc, PlacesError) and exc.retry is not None:
            result["retryAfterSeconds"] = exc.retry
    except ValueError:
        result = {"status": "error", "code": "invalid_response", "message": "無法判讀地圖資料，請勿自動重試。"}
    except (click.Abort, KeyboardInterrupt, EOFError):
        result = {"status": "error", "code": "cancelled", "message": "已取消。"}
    result.update(schemaVersion=1, creditsUsed=None if search.pending else search.credits)
    if search.pending:
        result["knownCreditsUsed"] = search.credits
    if search.estimated:
        result["estimated"] = True
    if as_json:
        click.echo(json.dumps(result, ensure_ascii=False, allow_nan=False))
    elif result["status"] == "error":
        retry = result.get("retryAfterSeconds")
        delay = f"（{retry} 秒後再試）" if retry else ""
        click.echo(f"{result['code']}: {result['message']}{delay}", err=True)
    else:
        _display(result)
    amount = f"unknown (confirmed: {search.credits})" if search.pending else str(search.credits)
    click.echo(f"credits: {amount} Serper" + (" (estimated)" if search.estimated else ""), err=True)
    if result["status"] == "error":
        raise click.exceptions.Exit(1)

"""YouTube gateway requests. Never forward arbitrary URLs, cookies or downloader settings."""
import re
from urllib.parse import parse_qs, unquote, urlsplit

import click
import requests

from ..utils.remote import gateway_post


_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_ID = re.compile(r"[0-9A-Za-z_-]{11}")


def _url(value):
    if len(value) > 4096 or not value.isprintable() or "\\" in value:
        raise click.BadParameter("Invalid YouTube URL")
    try:
        parts = urlsplit(value if "://" in value else "https://" + value)
    except ValueError:
        raise click.BadParameter("Invalid YouTube URL") from None
    if parts.scheme not in ("https", "http") or parts.netloc.lower() not in _HOSTS | {"youtu.be", "www.youtu.be"}:
        raise click.BadParameter("Expected a YouTube URL")
    return parts


def video_id(value):
    if _ID.fullmatch(value):
        return value
    parts = _url(value)
    path = parts.path.rstrip("/")
    if parts.hostname in ("youtu.be", "www.youtu.be"):
        candidate = path[1:]
    elif path == "/watch":
        ids = parse_qs(parts.query, keep_blank_values=True).get("v", [])
        candidate = ids[0] if len(ids) == 1 else ""
    else:
        match = re.fullmatch(r"/(?:shorts|embed|live|v)/([^/]+)", path)
        candidate = match[1] if match else ""
    if not _ID.fullmatch(candidate):
        raise click.BadParameter("Invalid YouTube video ID")
    return candidate


def channel_key(value):
    value = value.strip()
    if "/" in value:
        parts = _url(value)
        if parts.hostname not in _HOSTS:
            raise click.BadParameter("Expected a YouTube channel URL")
        key = re.sub(r"/(videos|streams|shorts)$", "", unquote(parts.path[1:].rstrip("/")))
        if key.startswith("channel/"):
            key = key[8:]
    elif re.fullmatch(r"UC[0-9A-Za-z_-]{22}", value):
        return value
    else:
        key = value if value.startswith("@") else "@" + value
    if not re.fullmatch(r"UC[0-9A-Za-z_-]{22}|(?:@|user/|c/)[\w-][\w.-]{0,99}", key):
        raise click.BadParameter("Invalid YouTube channel")
    return key


def _request(route, body):
    try:
        response = gateway_post(route, body)
        payload = response.json()
    except (requests.RequestException, ValueError):
        return {"error": "YouTube gateway request failed"}
    if not isinstance(payload, dict) or response.status_code != 200:
        message = payload.get("error") if isinstance(payload, dict) else None
        return {"error": message or f"Gateway HTTP {response.status_code}"}
    return payload


def listing(**body):
    result = _request("/gw/youtube", body)
    if "error" not in result and not isinstance(result.get("videos"), list):
        return {"error": "Invalid gateway listing"}
    return result


def transcript(vid, lang, list_langs, scrape_fallback):
    result = _request("/gw/youtube", dict(op="transcript", video_id=vid, lang=lang, list_langs=list_langs))
    if (scrape_fallback and not list_langs and not lang and result.get("code") == "youtube_denied"):
        return _scrape_transcript(vid)
    if "error" not in result and (not isinstance(result.get("available_languages"), list)
                                  or not list_langs and not result.get("transcript")):
        return {"error": "Invalid gateway transcript"}
    return result


def _scrape_transcript(vid):
    # A single ordinary /v2/scrape, with its usual cache, quota and billing.
    # Only Firecrawl's dedicated transcript section counts, never the general
    # watch page, fenced description (which may contain headings), or endscreen.
    url = f"https://www.youtube.com/watch?v={vid}"
    payload = _request("/v2/scrape", {"url": url, "formats": ["markdown"]})
    if "error" in payload:
        return payload
    data = payload.get("data") or {}
    meta = data.get("metadata") or {}
    credits = meta.get("gwCreditsUsed", (payload.get("gw") or {}).get("gwCreditsUsed"))
    click.echo(f"YouTube scrape fallback credits: {credits if credits is not None else 'unknown'}", err=True)
    md = (data.get("markdown") or "").replace("\r\n", "\n")
    section = md.rsplit("```", 1)[-1]
    match = re.search(r"(?m)^## Transcript[ \t]*\n", section)
    text = re.split(r"(?m)^#{1,6} ", section[match.end():], maxsplit=1)[0].strip() if match else ""
    if not text or len(text.encode()) > 1024 * 1024:
        return {"error": "No usable transcript in Firecrawl response"}
    title = re.search(r"(?m)^# \[(.+?)\]\(", md)
    author = re.search(r"(?m)^\*\*Uploaded by\*\*: \[(.+?)\]\(", md)
    return dict(video_id=vid, title=title[1] if title else meta.get("title") or "Unknown",
                channel=author[1] if author else "Unknown", channel_id="", description="", upload_date="",
                view_count=0, duration=0, language="unknown", available_languages=[], transcript=text,
                transcription_method="firecrawl-scrape", gwCreditsUsed=credits)

"""fcrawl yt-transcribe: ElevenLabs transcription of a caption-less YouTube video, through the gateway.

Two steps, and only the second spends money:

    fcrawl yt-transcribe URL                      # quote: price, quote id (exit code 3)
    fcrawl yt-transcribe URL --confirm tq_...     # transcribe, wait, print the transcript
    fcrawl yt-transcribe --job tq_...             # wait again for a confirmed job

A cached transcript (someone already paid for the same video and options) is printed by the
first call, free, without a confirmation. Only the 11-character video id is sent, never the URL.
"""

from __future__ import annotations

import json
import math
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional

import click
import requests

from ..utils.config import is_gateway
from ..utils.output import err_console
from ..utils.remote import gateway_post
from . import yt_remote

ROUTE = "/gw/transcribe"
QUOTE_EXIT = 3  # "you got a price, not a transcript"
WAIT = 25  # seconds per long-poll; the gateway caps it at 25
MAX_WAIT_TOTAL = 45 * 60
QUOTE_ID = re.compile(r"tq_[a-z2-7]{26}")
QUOTE_OPTIONS = ("lang", "speakers", "no_diarize", "no_events", "clean", "even_if_captions", "no_cache")


class GatewayError(Exception):
    def __init__(self, status: int, payload: dict):
        self.status = status
        self.payload = payload
        self.code = payload.get("code") or ""
        self.details = payload.get("details") if isinstance(payload.get("details"), dict) else {}
        super().__init__(payload.get("error") or f"Gateway HTTP {status}")


def call(body: dict, *, timeout: float = 65) -> tuple[int, dict]:
    """One POST; keeps the gateway's code and details (yt_remote._request drops them)."""
    try:
        response = gateway_post(ROUTE, body, timeout=timeout)
        payload = response.json()
    except (requests.RequestException, ValueError):
        raise GatewayError(0, {"error": "transcribe gateway request failed (the result is unknown; check "
                                        "with --job if you had confirmed)"}) from None
    if not isinstance(payload, dict):
        raise GatewayError(response.status_code, {"error": f"Gateway HTTP {response.status_code}"})
    if response.status_code not in (200, 202):
        raise GatewayError(response.status_code, payload)
    return response.status_code, payload


def clock(seconds: Optional[float]) -> str:
    if not isinstance(seconds, (int, float)) or seconds < 0:
        return "--:--"
    s = int(seconds)
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def money(value: Any) -> str:
    """For people: rounded UP to a hundredth of a cent, so the shown price is never below the real one."""
    if not isinstance(value, (int, float)):
        return "US$?"
    return f"US${math.ceil(round(value * 1_000_000) / 100) / 10_000:.4f}"


def exact_usd(q: dict, key: str) -> str:
    """The gateway's exact six-decimal amount, to send back unchanged as --max-usd."""
    micro = q.get(key + "_micro")
    if isinstance(micro, int):
        return f"{micro / 1_000_000:.6f}"
    value = q.get(key)
    return f"{value:.6f}" if isinstance(value, (int, float)) else ""


def one_line(value: Any) -> str:
    return " ".join(str(value).split())


# --- rendering --------------------------------------------------------------------------------


def quote_text(q: dict) -> str:
    budget = q.get("budget") or {}
    captions = ", ".join(q.get("captions") or []) or "none"
    lines = [
        f"Title: {q.get('title', '')}",
        f"Channel: {q.get('channel', '')}",
        f"Video: https://youtu.be/{q['video_id']}",
        f"Duration: {clock(q.get('duration'))}",
        f"Captions: {captions}",
        f"Quote: ElevenLabs {q.get('model', '')}, ~{q.get('quoted_seconds', 0):,} s of audio → {money(q.get('usd'))} "
        f"(at most {q.get('max_seconds', 0):,} s / {money(q.get('max_usd'))})",
        f"Today: {budget.get('usedSeconds', 0):,} / {budget.get('capSeconds', 0):,} s used "
        f"(gateway: {budget.get('gatewayUsedSeconds', 0):,} / {budget.get('gatewayCapSeconds', 0):,} s)",
        f"Expires: {q.get('expires_at', '')} (single use). Nothing has been charged.",
        "",
        "To transcribe (this spends money; show the user this quote and wait for their OK first):",
        f"  fcrawl yt-transcribe {q['video_id']} --confirm {q['quote_id']}"
        + (f" --max-usd {exact_usd(q, 'max_usd')}" if exact_usd(q, "max_usd") else ""),
        f"RESULT status=quote quote_id={q['quote_id']} video_id={q['video_id']} seconds={q.get('quoted_seconds')} "
        f"max_seconds={q.get('max_seconds')} usd={q.get('usd')} max_usd={q.get('max_usd')} "
        f"expires={q.get('expires_at')}",
    ]
    return "\n".join(lines)


def markdown(r: dict) -> str:
    if r.get("cached"):
        cost = "from the shared cache, free"
    else:
        cost = f"charged {r.get('charged_seconds', 0):,} s ≈ {money(r.get('usd'))}"
        if r.get("estimated"):
            cost += " (estimated: ElevenLabs did not report the length)"
    lang = r.get("language_code") or "?"
    if r.get("language_probability") is not None:
        lang += f" ({r['language_probability']})"
    if r.get("converted"):
        lang += f", converted to Traditional Chinese with OpenCC {r['converted']}"
    lines = [
        f"# {one_line(r.get('title', '')) or r.get('video_id')}",
        "",
        f"- Video: https://youtu.be/{r.get('video_id')}",
        f"- Channel: {one_line(r.get('channel', ''))}",
        f"- Duration: {clock(r.get('duration'))}",
        f"- Transcription: ElevenLabs {r.get('model', '')} ({r.get('method', '')}), {cost}",
        f"- Language: {lang}",
        "- Speakers (S0, S1, …) are labelled automatically; names and terms may be misheard.",
        "",
    ]
    for seg in r.get("segments") or []:
        lines.append(f"**[{clock(seg.get('start'))}] {seg.get('speaker', 'S?')}**：{seg.get('text', '')}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def plain(r: dict) -> str:
    return "\n".join(seg.get("text", "") for seg in r.get("segments") or []) + "\n"


def srt(r: dict) -> str:
    def stamp(t: float) -> str:
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3_600_000)
        m, ms = divmod(ms, 60_000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    out, n = [], 0
    for seg in r.get("segments") or []:
        start, end = seg.get("start"), seg.get("end")
        if not isinstance(start, (int, float)):
            continue
        if not isinstance(end, (int, float)) or end <= start:
            end = start + 2
        n += 1
        out += [str(n), f"{stamp(start)} --> {stamp(end)}", f"{seg.get('speaker', '')}: {seg.get('text', '')}", ""]
    return "\n".join(out)


def emit(text: str, output: Optional[str], status_line: str) -> None:
    if output:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        click.echo(f"RESULT path={path} {status_line}")
    else:
        click.echo(text, nl=not text.endswith("\n"))


def show_result(r: dict, fmt: str, output: Optional[str], raw_json: Optional[str], simplified: bool) -> None:
    if raw_json:
        _, payload = call({"op": "raw", "quote_id": r["quote_id"]})
        path = Path(raw_json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload.get("raw"), ensure_ascii=False, indent=1), encoding="utf-8")
        click.echo(f"raw ElevenLabs JSON (Simplified, untouched): {path}", err=True)
    text = {"json": lambda: json.dumps(r, ensure_ascii=False, indent=2) + "\n", "plain": lambda: plain(r),
            "srt": lambda: srt(r)}.get(fmt, lambda: markdown(r))()
    charged = 0 if r.get("cached") else r.get("charged_seconds", 0)
    emit(text, output, f"status=done quote_id={r.get('quote_id')} video_id={r.get('video_id')} "
                       f"charged_seconds={charged} usd={0 if r.get('cached') else r.get('usd')}")
    if not output:
        err_console.print(f"[dim]{'cached, free' if r.get('cached') else f'charged {charged} s ≈ ' + money(r.get('usd'))}"
                          f" · quote {r.get('quote_id')}[/dim]", highlight=False)


def fail(exc: GatewayError, qid: Optional[str] = None, vid: Optional[str] = None) -> None:
    msg = str(exc)
    d = exc.details
    if "chargedSeconds" in d:
        msg += f" (charged {d['chargedSeconds']} s ≈ {money(d.get('usd'))}{', estimated' if d.get('estimated') else ''})"
    click.echo(f"Error: {msg}", err=True)
    tips = {
        "transcribe_not_enabled": "Transcription spends real money; Arthur enables it per token.",
        "captions_available": "This video has captions: fcrawl yt-transcript URL (free). "
                              "--even-if-captions transcribes anyway.",
        "captions_unknown": "Don't pay for a video that may have captions: retry fcrawl yt-transcript later.",
        "quote_expired": "Ask for a new quote (free): fcrawl yt-transcribe URL",
        "quote_stale": "Ask for a new quote (free): fcrawl yt-transcribe URL",
        "video_unfetchable": "Often temporary: ask for a new quote later. Do not loop.",
        "personal_quota": "Today's transcription budget is used up; it resets at Taipei midnight.",
        "gateway_quota": "The gateway's daily transcription budget is used up; it resets at Taipei midnight.",
        "job_interrupted": "Ask Arthur before trying again: it was already charged.",
        "upstream_busy": f"Nothing was charged; the same quote can be confirmed again shortly"
                         f"{f': --confirm {qid}' if qid else ''}.",
        "upstream_unreachable": "Nothing was charged; the same quote can be confirmed again shortly.",
        "transcription_in_progress": (
            "Someone is transcribing this video right now. To pick up their transcript only if it is cached "
            f"(free; otherwise refused and nothing is spent), try later: "
            f"fcrawl yt-transcribe {vid or 'VIDEO'} --confirm {qid or 'QUOTE_ID'} --max-usd 0. "
            "Do NOT confirm without --max-usd 0 on the assumption it will be free: if their job failed or "
            "the cache was cleared, that pays again and needs the user's OK again."),
        "dispatch_quota": "Too many ElevenLabs calls today; it resets at Taipei midnight.",
        "probe_quota": "Too many quotes today; it resets at Taipei midnight.",
        "availability_unknown": "YouTube did not say whether the video is public, so it can't be quoted.",
        "over_max_usd": "The job could cost more than --max-usd. With --max-usd 0 this means the transcript is not "
                        "cached, so getting it costs money: show the user the quote again and ask before confirming "
                        "with the amount it printed.",
        "restarted": f"The gateway restarted before ElevenLabs was called; nothing was charged"
                     f"{f'. Confirm again: --confirm {qid}' if qid else ''}.",
        "transcribe_paused": "Transcription is paused on the gateway; tell Arthur. Do not retry.",
    }
    if exc.code in tips:
        click.echo(f"Tip: {tips[exc.code]}", err=True)
    if exc.code in ("upstream_error", "upstream_timeout") and d.get("jobStatus") == "unknown":
        click.echo("Tip: do not retry automatically; the charge may be real. Tell the user.", err=True)
    raise SystemExit(1)


def wait_for(qid: str, simplified: bool, quiet: bool) -> dict:
    started = time.monotonic()
    while True:
        asked = time.monotonic()
        try:
            status, payload = call({"op": "status", "quote_id": qid, "wait": WAIT, "simplified": simplified})
        except GatewayError as exc:
            fail(exc, qid)
        if status == 200:
            return payload
        # A 202 that came back early (an older gateway, or no long-poll) must not turn into a busy loop.
        pause = payload.get("poll_after", 5)
        pause = min(max(pause, 1), 30) if isinstance(pause, (int, float)) else 5
        early = pause - (time.monotonic() - asked)
        if early > 0:
            time.sleep(early)
        elapsed = int(time.monotonic() - started)
        if not quiet:
            click.echo(f"transcribing… {payload.get('elapsed', elapsed)} s", err=True)
        if elapsed > MAX_WAIT_TOTAL:
            click.echo(f"Still running. Wait again later: fcrawl yt-transcribe --job {qid}", err=True)
            raise SystemExit(1)


@click.command("yt-transcribe")
@click.argument("url", required=False)
@click.option("--confirm", "confirm_id", metavar="QUOTE_ID", help="Run (and pay for) a quote you were shown.")
@click.option("--job", "job_id", metavar="QUOTE_ID", help="Wait again for a confirmed job (no new charge).")
@click.option("--max-usd", type=float, help="With --confirm: refuse if the job could cost more than this.")
@click.option("-l", "--lang", help="Language hint, ISO 639 code (zh, en, ja…). Default: detect.")
@click.option("--speakers", type=click.IntRange(1, 32), help="At most this many speakers.")
@click.option("--no-diarize", is_flag=True, help="Don't label speakers.")
@click.option("--no-events", is_flag=True, help="Don't tag sounds like [laughter].")
@click.option("--clean", is_flag=True, help="Drop filler words and false starts (no_verbatim).")
@click.option("--even-if-captions", is_flag=True, help="Quote even though the video has captions.")
@click.option("--no-cache", is_flag=True, help="Pay for a fresh transcript even if one is cached.")
@click.option("--plain", "fmt", flag_value="plain", help="Text only, one line per speaker turn.")
@click.option("--srt", "fmt", flag_value="srt", help="SubRip subtitles.")
@click.option("--json", "fmt", flag_value="json", help="Full JSON (segments, cost, metadata).")
@click.option("--raw-json", type=click.Path(dir_okay=False), help="Also save ElevenLabs' untouched JSON here.")
@click.option("--simplified", is_flag=True, help="Keep Simplified Chinese (default: Traditional, OpenCC s2tw).")
@click.option("-o", "--output", type=click.Path(dir_okay=False), help="Write the transcript to a file.")
@click.option("-q", "--quiet", is_flag=True, help="No progress lines.")
def yt_transcribe(url, confirm_id, job_id, max_usd, lang, speakers, no_diarize, no_events, clean,
                  even_if_captions, no_cache, fmt, raw_json, simplified, output, quiet):
    """Transcribe a YouTube video WITHOUT captions with ElevenLabs Scribe (gateway, costs money).

    First run without --confirm: you get a price and a quote id (exit code 3), nothing is spent.
    Show the quote to the user; only after they agree, run it again with --confirm QUOTE_ID.
    If the video has captions, use `fcrawl yt-transcript` instead (free).

    \b
    Examples:
        fcrawl yt-transcribe "https://youtu.be/VIDEO_ID"                 # quote
        fcrawl yt-transcribe "https://youtu.be/VIDEO_ID" --confirm tq_…  # transcribe
        fcrawl yt-transcribe --job tq_… -o transcript.md                 # wait again
    """
    if not is_gateway():
        raise click.UsageError("yt-transcribe needs gateway mode (Arthur's token). Local alternative: "
                               "fcrawl yt-transcript URL in direct mode with the optional ASR extra.")
    fmt = fmt or "markdown"
    chosen = dict(lang=lang, speakers=speakers, no_diarize=no_diarize, no_events=no_events, clean=clean,
                  even_if_captions=even_if_captions, no_cache=no_cache)
    if confirm_id and job_id:
        raise click.UsageError("use either --confirm or --job")
    if (confirm_id or job_id) and any(chosen[k] for k in QUOTE_OPTIONS):
        raise click.UsageError("transcription options belong to the quote (the first call); a quote's "
                               "options can't be changed when confirming")
    if max_usd is not None and not confirm_id:
        raise click.UsageError("--max-usd goes with --confirm")
    if max_usd is not None and not 0 <= max_usd <= 1000:
        raise click.BadParameter("must be 0-1000", param_hint="--max-usd")

    if job_id:
        if url:
            raise click.UsageError("--job takes no URL")
        if not QUOTE_ID.fullmatch(job_id):
            raise click.BadParameter("invalid quote id", param_hint="--job")
        show_result(wait_for(job_id, simplified, quiet), fmt, output, raw_json, simplified)
        return
    if not url:
        raise click.UsageError("missing the YouTube URL (or --job QUOTE_ID)")
    vid = yt_remote.video_id(url)

    if confirm_id:
        if not QUOTE_ID.fullmatch(confirm_id):
            raise click.BadParameter("invalid quote id", param_hint="--confirm")
        body: dict[str, Any] = {"op": "confirm", "quote_id": confirm_id, "video_id": vid, "simplified": simplified}
        if max_usd is not None:
            body["max_usd"] = max_usd
        try:
            status, payload = call(body)
        except GatewayError as exc:
            fail(exc, confirm_id, vid)
        if status == 202:
            if not quiet:
                click.echo(f"confirmed: up to {payload.get('reserved_seconds')} s reserved "
                           f"(≤ {money(payload.get('max_usd'))}). Ctrl-C is safe; resume with: "
                           f"fcrawl yt-transcribe --job {confirm_id}", err=True)
            try:
                payload = wait_for(confirm_id, simplified, quiet)
            except KeyboardInterrupt:
                click.echo(f"\nThe job keeps running on the gateway. Resume: fcrawl yt-transcribe --job {confirm_id}",
                           err=True)
                raise SystemExit(130)
        show_result(payload, fmt, output, raw_json, simplified)
        return

    body = {"op": "quote", "video_id": vid, "lang": lang, "speakers": speakers, "diarize": not no_diarize,
            "events": not no_events, "clean": clean, "even_if_captions": even_if_captions, "no_cache": no_cache,
            "simplified": simplified}
    try:
        _, payload = call(body)
    except GatewayError as exc:
        fail(exc)
    if payload.get("status") == "done":  # cached: free, no confirmation needed
        show_result(payload, fmt, output, raw_json, simplified)
        return
    if fmt == "json":
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        click.echo(quote_text(payload))
    sys.exit(QUOTE_EXIT)

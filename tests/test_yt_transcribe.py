"""fcrawl yt-transcribe against a scripted gateway: no network, nothing billed."""
import json

import pytest
import requests
from click.testing import CliRunner

from fcrawl.commands import yt_remote, yt_transcribe, yt_transcript

VID = "AAabcde_-12"
URL = f"https://youtu.be/{VID}?si=private"
QID = "tq_" + "a" * 26
QUOTE = {"status": "quote", "quote_id": QID, "video_id": VID, "title": "測試", "channel": "Ch", "duration": 1047,
         "captions": [], "quoted_seconds": 1047, "max_seconds": 1078, "usd": 0.058167, "usd_micro": 58167,
         "max_usd": 0.059889, "max_usd_micro": 59889,
         "model": "scribe_v3", "expires_at": "2026-12-17T12:00:00+00:00",
         "budget": {"usedSeconds": 0, "capSeconds": 14400, "gatewayUsedSeconds": 0, "gatewayCapSeconds": 21600}}
DONE = {"status": "done", "quote_id": QID, "video_id": VID, "title": "測試", "channel": "Ch", "duration": 1047,
        "cached": False, "charged_seconds": 1047, "usd": 0.0582, "estimated": False, "model": "scribe_v3",
        "method": "elevenlabs-scribe-v3-source-url", "language_code": "zho", "language_probability": 1.0,
        "converted": "s2tw", "speakers": 2,
        "segments": [{"speaker": "S0", "start": 0.0, "end": 2.5, "text": "這個程序 [嘆氣 ×3]"},
                     {"speaker": "S1", "start": 65.2, "end": 70.0, "text": "你好"}]}


@pytest.fixture
def gw(monkeypatch):
    calls, replies = [], []

    def post(route, body, *, timeout=65):
        calls.append((route, body))
        item = replies.pop(0)
        if isinstance(item, Exception):
            raise item
        status, data = item
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(data).encode()
        return response

    monkeypatch.setattr(yt_transcribe, "gateway_post", post)
    monkeypatch.setattr(yt_transcribe, "is_gateway", lambda: True)
    monkeypatch.setattr(yt_transcribe.time, "sleep", sleeps.append)
    return calls, replies


sleeps: list = []


@pytest.fixture(autouse=True)
def _no_sleeps():
    sleeps.clear()


def run(*args):
    return CliRunner().invoke(yt_transcribe.yt_transcribe, list(args))


def test_quote_prints_price_and_exits_3(gw):
    calls, replies = gw
    replies.append((200, QUOTE))
    r = run(URL)
    assert r.exit_code == yt_transcribe.QUOTE_EXIT, r.output
    assert "US$0.0582" in r.stdout and "US$0.0599" in r.stdout and "Nothing has been charged" in r.stdout
    # the exact six-decimal maximum, to be sent back unchanged
    assert f"--confirm {QID} --max-usd 0.059889" in r.stdout
    line = [x for x in r.stdout.splitlines() if x.startswith("RESULT ")][0]
    assert f"status=quote quote_id={QID} video_id={VID} seconds=1047 max_seconds=1078" in line
    # only the id leaves the machine, never the URL or its ?si= tracking parameter
    assert calls == [("/gw/transcribe", {"op": "quote", "video_id": VID, "lang": None, "speakers": None,
                                         "diarize": True, "events": True, "clean": False,
                                         "even_if_captions": False, "no_cache": False, "simplified": False})]


def test_quote_options_are_sent(gw):
    calls, replies = gw
    replies.append((200, QUOTE))
    r = run(URL, "-l", "zh", "--speakers", "4", "--no-events", "--clean", "--even-if-captions", "--no-cache")
    assert r.exit_code == 3
    body = calls[0][1]
    assert body["lang"] == "zh" and body["speakers"] == 4 and body["events"] is False and body["clean"] is True
    assert body["even_if_captions"] is True and body["no_cache"] is True


def test_cached_result_is_printed_without_confirm(gw):
    calls, replies = gw
    replies.append((200, {**DONE, "cached": True, "charged_seconds": 0, "method": "cache"}))
    r = run(URL)
    assert r.exit_code == 0 and "**[00:00] S0**：這個程序 [嘆氣 ×3]" in r.stdout and "free" in r.stdout
    assert len(calls) == 1


def test_confirm_waits_then_prints_markdown(gw):
    calls, replies = gw
    replies.extend([(202, {"status": "running", "quote_id": QID, "reserved_seconds": 1078, "max_usd": 0.0599}),
                    (202, {"status": "running", "elapsed": 25}), (200, DONE)])
    r = run(URL, "--confirm", QID, "--max-usd", "0.07")
    assert r.exit_code == 0, r.output
    assert "# 測試" in r.stdout and "**[01:05] S1**：你好" in r.stdout and "charged 1,047 s" in r.stdout
    assert calls[0][1] == {"op": "confirm", "quote_id": QID, "video_id": VID, "simplified": False, "max_usd": 0.07}
    assert calls[1][1] == {"op": "status", "quote_id": QID, "wait": 25, "simplified": False}
    assert "--job " + QID in r.stderr


@pytest.mark.parametrize("flag,check", [
    ("--plain", lambda out: out == "這個程序 [嘆氣 ×3]\n你好\n"),
    ("--srt", lambda out: "00:01:05,200 --> 00:01:10,000\nS1: 你好" in out),
    ("--json", lambda out: json.loads(out)["segments"][1]["text"] == "你好"),
])
def test_formats(gw, flag, check):
    _, replies = gw
    replies.append((200, DONE))
    r = run("--job", QID, flag)
    assert r.exit_code == 0 and check(r.stdout), r.stdout


def test_output_file_and_raw_json(gw, tmp_path):
    calls, replies = gw
    replies.extend([(200, DONE), (200, {"quote_id": QID, "raw": {"text": "这个"}})])
    out, raw = tmp_path / "t.md", tmp_path / "raw.json"
    r = run("--job", QID, "-o", str(out), "--raw-json", str(raw))
    assert r.exit_code == 0 and "你好" in out.read_text(encoding="utf-8")
    assert json.loads(raw.read_text(encoding="utf-8")) == {"text": "这个"}
    assert f"RESULT path={out} status=done quote_id={QID}" in r.stdout
    assert calls[1][1] == {"op": "raw", "quote_id": QID}


@pytest.mark.parametrize("args", [
    [URL, "--confirm", QID, "--lang", "zh"], [URL, "--confirm", QID, "--no-cache"], ["--job", QID, URL],
    [URL, "--confirm", "tq_bad"], ["--job", "nope"], [URL, "--max-usd", "1"], [URL, "--confirm", QID, "--job", QID],
    [], ["https://evil.test/watch?v=" + VID], [URL, "--confirm", QID, "--max-usd", "-1"],
])
def test_usage_errors_never_call_gateway(gw, args):
    calls, _ = gw
    r = run(*args)
    assert r.exit_code == 2 and calls == [], (args, r.output)


def test_direct_mode_refused(monkeypatch):
    monkeypatch.setattr(yt_transcribe, "is_gateway", lambda: False)
    r = run(URL)
    assert r.exit_code == 2 and "gateway mode" in r.output


@pytest.mark.parametrize("status,payload,tip", [
    (409, {"error": "captions_available: has captions", "code": "captions_available",
           "details": {"languages": ["en"]}}, "fcrawl yt-transcript"),
    (403, {"error": "transcribe_not_enabled: no", "code": "transcribe_not_enabled"}, "per token"),
    (429, {"error": "personal_quota: used", "code": "personal_quota"}, "Taipei midnight"),
    (410, {"error": "quote_expired: old", "code": "quote_expired"}, "new quote"),
])
def test_errors_keep_code_and_explain(gw, status, payload, tip):
    calls, replies = gw
    replies.append((status, payload))
    r = run(URL)
    assert r.exit_code == 1 and payload["error"] in r.stderr and tip in r.stderr
    assert len(calls) == 1  # never retried


def test_unknown_charge_is_reported_and_not_retried(gw):
    calls, replies = gw
    replies.extend([(202, {"status": "running", "quote_id": QID}),
                    (502, {"error": "upstream_error: ElevenLabs HTTP 500", "code": "upstream_error",
                           "details": {"jobStatus": "unknown", "chargedSeconds": 1078, "estimated": True,
                                       "usd": 0.0599}})])
    r = run(URL, "--confirm", QID)
    assert r.exit_code == 1 and "charged 1078 s" in r.stderr and "do not retry" in r.stderr
    assert len(calls) == 2


def test_reopened_quote_says_nothing_charged(gw):
    _, replies = gw
    replies.extend([(202, {"status": "running"}),
                    (503, {"error": "upstream_busy: slow", "code": "upstream_busy",
                           "details": {"jobStatus": "open", "chargedSeconds": 0}})])
    r = run(URL, "--confirm", QID)
    assert r.exit_code == 1 and "Nothing was charged" in r.stderr and f"--confirm {QID}" in r.stderr


def test_transport_failure_after_confirm_points_to_job(gw):
    _, replies = gw
    replies.append(requests.ConnectionError("reset"))
    r = run(URL, "--confirm", QID)
    assert r.exit_code == 1 and "--job" in r.stderr


# --- yt-transcript points to yt-transcribe ---------------------------------------------------


@pytest.fixture
def subtitles(monkeypatch):
    replies = []

    def post(path, body):
        response = requests.Response()
        response.status_code, data = replies.pop(0)
        response._content = json.dumps(data).encode()
        return response

    monkeypatch.setattr(yt_remote, "gateway_post", post)
    monkeypatch.setattr(yt_transcript, "load_config", lambda: dict(gateway_token="t"))
    return replies


@pytest.mark.parametrize("enabled,expect", [(True, "yt-transcribe URL` quotes"), (False, "Arthur has enabled")])
def test_no_captions_hint(subtitles, enabled, expect):
    subtitles.append((200, {"error": "No subtitles available for this video", "duration": 600,
                            "transcribe": {"enabled": enabled, "estimate_usd": 0.0333}}))
    r = CliRunner().invoke(yt_transcript.yt_transcript, [URL])
    assert r.exit_code != 0 and expect in r.output
    if enabled:
        assert "US$0.0333" in r.output


def test_no_hint_from_old_gateway(subtitles):
    subtitles.append((200, {"error": "No subtitles available for this video"}))
    r = CliRunner().invoke(yt_transcript.yt_transcript, [URL])
    assert r.exit_code != 0 and "yt-transcribe" not in r.output


def test_money_never_shows_less_than_the_price():
    assert yt_transcribe.money(0.033334) == "US$0.0334" and yt_transcribe.money(0.0333) == "US$0.0333"
    assert yt_transcribe.exact_usd({"max_usd_micro": 59889}, "max_usd") == "0.059889"


def test_early_202_waits_poll_after(gw):
    _, replies = gw
    replies.extend([(202, {"status": "running", "poll_after": 5}), (200, DONE)])
    r = run("--job", QID, "--plain")
    assert r.exit_code == 0 and len(sleeps) == 1 and 4 < sleeps[0] <= 5


@pytest.mark.parametrize("code,tip", [
    ("transcription_in_progress", f"fcrawl yt-transcribe {VID} --confirm {QID} --max-usd 0"),
    ("transcription_in_progress", "Do NOT confirm without --max-usd 0"),
    ("over_max_usd", "ask before confirming"), ("dispatch_quota", "Taipei midnight"),
    ("availability_unknown", "can't be quoted"), ("transcribe_paused", "Do not retry"),
])
def test_new_gateway_codes_explained(gw, code, tip):
    _, replies = gw
    replies.append((409, {"error": f"{code}: x", "code": code}))
    r = run(URL, "--confirm", QID)
    assert r.exit_code == 1 and tip in r.stderr

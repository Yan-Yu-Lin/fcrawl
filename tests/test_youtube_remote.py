"""Mode separation and billing behavior for the three YouTube commands."""
import json

import pytest
import requests
from click.testing import CliRunner

from fcrawl.commands import yt_channel, yt_remote, yt_search, yt_transcript

VID = "AAabcde_-12"
WATCH = f"https://www.youtube.com/watch?v={VID}"
DENIED = {"error": "YouTube denied access", "code": "youtube_denied"}


@pytest.fixture
def remote(monkeypatch):
    calls = []
    responses = []

    def post(path, body):
        calls.append((path, body))
        status, data = responses.pop(0)
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(data).encode()
        return response

    monkeypatch.setattr(yt_remote, "gateway_post", post)
    monkeypatch.setattr(yt_channel, "is_gateway", lambda: True)
    monkeypatch.setattr(yt_search, "is_gateway", lambda: True)
    monkeypatch.setattr(yt_transcript, "load_config", lambda: dict(gateway_token="t", yt_cookies_from_browser="secret"))
    return calls, responses


def test_channel_and_search_ids_only(remote):
    calls, responses = remote
    responses.extend([(200, {"videos": [{"id": VID}]})] * 2)
    result = CliRunner().invoke(yt_channel.yt_channel, ["https://youtube.com/@範例/videos?si=private", "--type",
                                                       "shorts", "--search", "news", "--ids-only"])
    assert result.exit_code == 0 and result.stdout.strip() == VID
    assert calls[0][1]["channel"] == "@範例" and calls[0][1]["content_type"] == "shorts"
    result = CliRunner().invoke(yt_search.yt_search, ["話題", "--sort", "date", "--ids-only"])
    assert result.exit_code == 0 and result.stdout.strip() == VID
    assert calls[1][1]["query"] == "話題" and calls[1][1]["sort"] == "date"


@pytest.mark.parametrize("url", ["https://youtube.com.evil.test/watch?v=" + VID, "file:///" + VID,
                                 "https://youtube.com@localhost/watch?v=" + VID, WATCH + "&v=" + VID,
                                 WATCH + "a", "https://youtu.be/" + VID + "/../x"])
def test_invalid_urls_never_reach_gateway(remote, url):
    result = CliRunner().invoke(yt_transcript.yt_transcript, [url])
    assert result.exit_code == 2 and not remote[0]


@pytest.mark.parametrize("args", [["--cookies-from-browser", "chrome"], ["--force-transcribe"],
                                  ["--scrape-fallback", "--lang", "es"], ["--scrape-fallback", "--list-langs"]])
def test_incompatible_options_cannot_trigger_asr_or_paid_calls(remote, args):
    result = CliRunner().invoke(yt_transcript.yt_transcript, [WATCH, *args])
    assert result.exit_code == 2 and not remote[0]


def test_list_languages_strips_private_query_and_cookies(remote):
    calls, responses = remote
    responses.append((200, {"available_languages": ["en", "zh-Hant"]}))
    result = CliRunner().invoke(yt_transcript.yt_transcript,
                                [f"https://youtu.be/{VID}?si=private", "--list-langs", "--json"])
    assert result.exit_code == 0 and json.loads(result.stdout)["available_languages"] == ["en", "zh-Hant"]
    assert calls == [("/gw/youtube", {"op": "transcript", "video_id": VID, "lang": None, "list_langs": True})]


@pytest.mark.parametrize("status,payload,opts", [(200, DENIED, []), (429, DENIED, ["--scrape-fallback"]),
                                                 (200, {"error": "No subtitles"}, ["--scrape-fallback"])])
def test_no_paid_or_local_retry_on_failure(remote, status, payload, opts):
    calls, responses = remote
    responses.append((status, payload))
    result = CliRunner().invoke(yt_transcript.yt_transcript, [WATCH, *opts])
    assert result.exit_code != 0 and payload["error"] in result.output and len(calls) == 1


def test_explicit_fallback_is_one_billed_scrape_and_only_the_transcript(remote):
    calls, responses = remote
    md = "## Description\n```\n## Transcript\nnot captions\n```\n\n## Transcript\n\nReal words\n\n## Endscreen\nother"
    responses.extend([(200, DENIED), (200, {"data": {"markdown": md, "metadata": {"gwCreditsUsed": 1}}})])
    result = CliRunner().invoke(yt_transcript.yt_transcript, [WATCH + "&list=private", "--scrape-fallback", "--json"])
    assert result.exit_code == 0 and json.loads(result.stdout)["transcript"] == "Real words"
    assert "credits: 1" in result.stderr
    assert calls[1:] == [("/v2/scrape", {"url": WATCH, "formats": ["markdown"]})]


def test_scrape_quota_error_is_final(remote):
    calls, responses = remote
    responses.extend([(200, DENIED), (429, {"error": "personal_quota: exhausted"})])
    result = CliRunner().invoke(yt_transcript.yt_transcript, [VID, "--scrape-fallback"])
    assert result.exit_code != 0 and "personal_quota" in result.output and len(calls) == 2


def test_transport_error_does_not_leak_or_try_direct(remote, monkeypatch):
    def fail(*args):
        raise requests.RequestException("sensitive")

    monkeypatch.setattr(yt_remote, "gateway_post", fail)
    result = CliRunner().invoke(yt_search.yt_search, ["query"])
    assert result.exit_code != 0 and "gateway request failed" in result.output and "sensitive" not in result.output


def test_direct_can_still_force_local_transcription(remote, monkeypatch):
    monkeypatch.setattr(yt_transcript, "load_config", lambda: {"gateway_token": None})

    def local(self, url, preferred_lang):
        assert self.force_transcribe and self.cookies_from_browser == "chrome" and url == WATCH
        return {"transcript": "local text"}

    monkeypatch.setattr(yt_transcript.YouTubeTranscriptDownloader, "get_transcript", local)
    result = CliRunner().invoke(yt_transcript.yt_transcript,
                                [WATCH, "--cookies-from-browser", "chrome", "-t", "--json"])
    assert result.exit_code == 0 and "local text" in result.stdout and not remote[0]

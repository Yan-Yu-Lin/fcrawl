"""Gateway-mode client behaviour (astra review 2026-10-30, findings 11/13/14/15/17/19)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import click
import pytest
from click.testing import CliRunner

from fcrawl.commands import _x_gateway as gw
from fcrawl.utils.cache import metadata_to_dict, result_to_dict


def _tweet_page(ids, cursor=None, cursor_type="Bottom", reply_to=None, author="auth"):
    """Minimal GraphQL timeline page twscrape's parser accepts."""
    entries = []
    for i in ids:
        legacy = {
            "id_str": str(i), "full_text": f"tweet {i}", "created_at": "Wed Oct 30 10:00:00 +0000 2026",
            "user_id_str": "1", "conversation_id_str": "1", "lang": "en",
            "entities": {}, "favorite_count": 0, "retweet_count": 0, "reply_count": 0, "quote_count": 0,
        }
        if reply_to:
            legacy["in_reply_to_status_id_str"] = str(reply_to)
        entries.append({
            "entryId": f"tweet-{i}",
            "content": {"entryType": "TimelineTimelineItem", "itemContent": {"itemType": "TimelineTweet", "tweet_results": {"result": {
                "__typename": "Tweet", "rest_id": str(i), "legacy": legacy,
                "core": {"user_results": {"result": {"__typename": "User", "rest_id": "1", "legacy": {
                    "screen_name": author, "name": "A", "created_at": "Wed Oct 30 10:00:00 +0000 2020",
                    "followers_count": 0, "friends_count": 0, "statuses_count": 0, "favourites_count": 0,
                    "listed_count": 0, "media_count": 0, "profile_image_url_https": "https://x/a.jpg",
                    "description": "", "location": "", "entities": {}}}}},
                "views": {"count": "0"},
            }}}},
        })
    if cursor:
        entries.append({"entryId": f"cursor-bottom-{cursor}", "content": {"entryType": "TimelineTimelineCursor", "cursorType": cursor_type, "value": cursor}})
    return {"data": {"search_by_raw_query": {"search_timeline": {"timeline": {"instructions": [{"type": "TimelineAddEntries", "entries": entries}]}}}}}


def test_14_collect_has_no_page_ceiling(monkeypatch):
    calls = []

    def fake_gql(op, variables, cursor=None):
        calls.append(cursor)
        n = len(calls)
        ids = list(range(n * 100, n * 100 + 20))
        return {"provider": "twscrape", "page": _tweet_page(ids, cursor=f"c{n}")}

    monkeypatch.setattr(gw, "gql", fake_gql)
    out = gw._collect("SearchTimeline", {"rawQuery": "x"}, 220)
    assert len(out) == 220 and len(calls) == 11


def test_14_collect_stops_on_stall(monkeypatch):
    def fake_gql(op, variables, cursor=None):
        return {"provider": "twscrape", "page": _tweet_page([1, 2], cursor="same")}

    monkeypatch.setattr(gw, "gql", fake_gql)
    assert len(gw._collect("SearchTimeline", {"rawQuery": "x"}, 50)) == 2


def test_13_replies_paginate_with_showmorethreads(monkeypatch):
    calls = []

    def fake_gql(op, variables, cursor=None):
        calls.append(cursor)
        if cursor is None:
            return {"provider": "twscrape", "page": _tweet_page([11, 12], cursor="more", cursor_type="ShowMoreThreads", reply_to=1)}
        return {"provider": "twscrape", "page": _tweet_page([13, 14], reply_to=1)}

    monkeypatch.setattr(gw, "gql", fake_gql)
    out = gw.fetch_replies(1, 4)
    assert [t.id for t in out] == [11, 12, 13, 14]
    assert calls == [None, "more"]


def test_15_self_mention_with_punctuation(monkeypatch):
    class T:
        def __init__(self, text):
            self.rawContent = text

    # exercise the helper through fetch_thread_and_replies' closure is awkward; replicate the rule
    import re

    def is_reply_to_others(t, author):
        content = t.rawContent.strip()
        if content.startswith("@"):
            m = re.match(r"@(\w+)", content)
            if m:
                return m.group(1).lower() != author.lower()
        return False

    assert is_reply_to_others(T("@author, continuing"), "author") is False
    assert is_reply_to_others(T("@author: more"), "author") is False
    assert is_reply_to_others(T("@someone hi"), "author") is True
    # the module uses the same regex
    import inspect
    assert 're.match(r"@(\\w+)", content)' in inspect.getsource(gw)


def test_17_metadata_extras_survive_serialization():
    from firecrawl.v2.types import Document, DocumentMetadata

    doc = Document(markdown="hi", metadata=DocumentMetadata(title="t", gwProvider="cache", gwCached=True, gwQuota={"usedToday": 3}))
    assert metadata_to_dict(doc.metadata)["gwProvider"] == "cache"
    cached = result_to_dict(doc)
    assert cached["metadata"]["gwQuota"] == {"usedToday": 3} and cached["metadata"]["gwCached"] is True


def test_19_config_masks_gateway_token(tmp_path, monkeypatch):
    from fcrawl.cli import cli

    rc = tmp_path / ".fcrawlrc"
    rc.write_text(json.dumps({"api_url": "http://gw:3800", "gateway_token": "fgw_dad_SECRETSECRETSECRET"}))
    monkeypatch.chdir(tmp_path)
    out = CliRunner().invoke(cli, ["config"]).output
    assert "SECRETSECRET" not in out and "gateway_token" in out


def test_11_search_no_cache_sends_header(monkeypatch):
    from fcrawl.commands import search as s

    seen = {}

    class R:
        status_code = 200
        def json(self):
            return {"organic": [], "credits": 1}

    def post(url, headers=None, json=None, timeout=None, allow_redirects=True):
        seen.update(headers or {})
        return R()

    monkeypatch.setattr(s.requests, "post", post)
    monkeypatch.setattr(s, "serper_target", lambda: ("http://gw/gw/search", "fgw_x"))
    s._serper_search("q", 5, None, None, "fgw_x", no_cache=True)
    assert seen.get("X-No-Cache") == "1"
    seen.clear()
    s._serper_search("q", 5, None, None, "fgw_x")
    assert "X-No-Cache" not in seen


def test_13_replies_survive_a_filtered_empty_page(monkeypatch):
    """Page 1 has only nested replies (none to our tweet) but a cursor; page 2 has the match."""
    calls = []

    def fake_gql(op, variables, cursor=None):
        calls.append(cursor)
        if cursor is None:
            return {"provider": "twscrape", "page": _tweet_page([21], cursor="c1", cursor_type="ShowMoreThreads", reply_to=99)}
        if cursor == "c1":
            return {"provider": "twscrape", "page": _tweet_page([22], cursor="c2", cursor_type="ShowMoreThreads", reply_to=1)}
        return {"provider": "twscrape", "page": _tweet_page([], cursor=None)}

    monkeypatch.setattr(gw, "gql", fake_gql)
    out = gw.fetch_replies(1, 4)
    assert [t.id for t in out] == [22]
    assert calls == [None, "c1", "c2"]


def test_13_replies_stop_after_three_empty_pages(monkeypatch):
    calls = []

    def fake_gql(op, variables, cursor=None):
        calls.append(cursor)
        n = len(calls)
        return {"provider": "twscrape", "page": _tweet_page([100 + n], cursor=f"c{n}", cursor_type="ShowMoreThreads", reply_to=99)}

    monkeypatch.setattr(gw, "gql", fake_gql)
    assert gw.fetch_replies(1, 4) == []
    assert len(calls) == 3


# --- security 2026-10-31 #14: never send the gateway token over plain http to the internet ---


@pytest.mark.parametrize("url", [
    "https://fcrawl.arthurlin.dev", "https://1.2.3.4:8443/", "http://192.168.1.120:3800", "http://10.0.0.5",
    "http://172.16.3.4:3800", "http://100.64.0.7:3800", "http://127.0.0.1:3800", "http://localhost:3800",
    "http://[::1]:3800", "http://jason.local:3800", "http://jason.lan", "http://jason.tail1234.ts.net:3800",
])
def test_sec14_gateway_url_allowed(url):
    from fcrawl.utils.config import check_gateway_url
    assert check_gateway_url(url) == url.rstrip("/")


@pytest.mark.parametrize("url", [
    "http://fcrawl.arthurlin.dev", "http://125.229.144.147:3800", "http://8.8.8.8", "http://example.com.evil",
    "http://jason.ts.net.evil.com", "ftp://192.168.1.120", "fcrawl.arthurlin.dev",
    "http://public.example\\@localhost:3800", "http://evil.com@localhost:3800", "http://user:pw@192.168.1.120:3800",
    "http://localhost:3800\tevil", "https://evil.com\\@fcrawl.arthurlin.dev",
])
def test_sec14_gateway_url_refused(url):
    from fcrawl.utils.config import InsecureGatewayURL, check_gateway_url
    with pytest.raises(InsecureGatewayURL, match="https://"):
        check_gateway_url(url)


def test_sec14_cli_refuses_before_any_request(tmp_path, monkeypatch):
    import requests
    from fcrawl.cli import cli

    rc = tmp_path / ".fcrawlrc"
    rc.write_text(json.dumps({"api_url": "http://fcrawl.arthurlin.dev", "gateway_token": "fgw_test_x"}))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("FIRECRAWL_API_URL", raising=False)
    monkeypatch.delenv("FCRAWL_GATEWAY_TOKEN", raising=False)

    def no_network(*a, **k):
        raise AssertionError("a request was attempted")

    monkeypatch.setattr(requests.Session, "request", no_network)
    result = CliRunner().invoke(cli, ["search", "hello"])
    assert result.exit_code != 0
    assert "https://" in result.output and "fgw_test_x" not in result.output

    from fcrawl.utils.config import InsecureGatewayURL, gateway_headers
    with pytest.raises(InsecureGatewayURL):
        gateway_headers({"api_url": "http://fcrawl.arthurlin.dev", "gateway_token": "fgw_test_x"})


def test_sec14_local_commands_and_help_still_work(tmp_path, monkeypatch):
    from fcrawl.cli import cli

    rc = tmp_path / ".fcrawlrc"
    rc.write_text(json.dumps({"api_url": "http://fcrawl.arthurlin.dev", "gateway_token": "fgw_test_x"}))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    for args in (["config"], ["cache", "--help"], ["yt-transcript", "--help"], ["scrape", "--help"],
                 ["x", "search", "--help"], ["reddit", "search", "--help"], ["dcard", "post", "--help"],
                 ["cache", "stats"]):
        result = CliRunner().invoke(cli, args)
        assert result.exit_code == 0, (args, result.output)
    import uuid
    result = CliRunner().invoke(cli, ["scrape", f"https://example.com/never-cached-{uuid.uuid4().hex}"])
    assert result.exit_code != 0 and "https://" in result.output


def test_sec14_x_gateway_refuses_with_clear_message(monkeypatch):
    import requests
    monkeypatch.setattr(gw, "load_config", lambda: {"api_url": "http://fcrawl.arthurlin.dev", "gateway_token": "fgw_t"})

    def no_network(*a, **k):
        raise AssertionError("a request was attempted")

    monkeypatch.setattr(requests, "post", no_network)
    with pytest.raises(gw.GatewayXError, match="https://"):
        gw.gql("SearchTimeline", {"rawQuery": "a"})


# --- goto tickets (2026-10-31) -------------------------------------------------


GOTO = "https://www.google.com/goto?url=CAES"


def test_goto_is_goto_and_label():
    from fcrawl.utils.goto import goto_label, is_goto

    assert is_goto(GOTO + "1") and is_goto("http://google.com.tw/goto?url=1")
    assert not is_goto("https://www.google.com/search?q=1") and not is_goto("https://google.evil.com/goto?url=1")
    assert goto_label(4) == "[goto #4]"
    assert goto_label(4, pending=True) == "[goto #4 pending]"
    assert goto_label(4, displayed="https://host › a › b...") == "[goto] https://host › a › b..."
    assert goto_label(4, displayed="https://host › a", pending=True) == "[goto pending] https://host › a"


def test_goto_search_marks_tickets_and_sends_batches_header(monkeypatch):
    from fcrawl.commands import search as s

    seen = {}

    class R:
        status_code = 200

        def json(self):
            return {"credits": 2, "organic": [
                {"title": "A", "link": "https://a.example/x", "snippet": "s", "position": 1, "gwBatch": 1, "gwGoto": False},
                {"title": "B", "link": GOTO + "b", "snippet": "s", "position": 2, "gwBatch": 1, "gwGoto": True,
                 "displayedLink": "https://b.example › docs › b..."},
                {"title": "C", "link": GOTO + "c", "snippet": "s", "position": 3, "gwBatch": 2, "gwGoto": True},
            ]}

    def post(url, headers=None, json=None, timeout=None, allow_redirects=True):
        seen.update(headers or {})
        return R()

    monkeypatch.setattr(s.requests, "post", post)
    monkeypatch.setattr(s, "serper_target", lambda: ("http://gw/gw/search", "fgw_x"))
    results, *_ = s._serper_search("q", 10, None, None, "fgw_x", batches=1)
    assert seen["X-Search-Batches"] == "1"
    assert [r.get("goto") for r in results] == [None, True, True]
    assert results[1]["displayed"] == "https://b.example › docs › b..." and results[1]["batch"] == 1
    assert s.shown_url(results[0]) == "https://a.example/x"
    assert s.shown_url(results[1]) == "[goto] https://b.example › docs › b..."
    assert s.shown_url(results[2]) == "[goto #3]"
    results[2]["resolved"] = "https://c.example/real"
    assert s.shown_url(results[2]) == "https://c.example/real"


def test_goto_resolve_results_marks_pending(monkeypatch):
    from fcrawl.commands import search as s

    results = [{"url": "https://a", "position": 1}, {"url": GOTO + "b", "goto": True, "position": 2},
               {"url": GOTO + "c", "goto": True, "position": 3}]

    def fake_resolve(urls, wait=False):
        assert urls == [GOTO + "b", GOTO + "c"] and wait is False
        return {GOTO + "b": {"resolved": "https://b.real", "status": "ok"}, GOTO + "c": {"resolved": None, "status": "cooldown"}}

    monkeypatch.setattr(s, "resolve_via_gateway", fake_resolve)
    assert s.resolve_results(results) == 1
    assert s.shown_url(results[1]) == "https://b.real"
    assert s.shown_url(results[2]) == "[goto #3 pending]"


def test_goto_search_flags(monkeypatch, tmp_path):
    from fcrawl.cli import cli

    rc = tmp_path / ".fcrawlrc"
    rc.write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)
    from fcrawl.commands import search as s
    seen = {}

    class R:
        status_code = 200

        def json(self):
            return {"credits": 1, "organic": [{"title": "A", "link": GOTO + "a", "snippet": "s", "position": 1,
                                                 "gwGoto": True, "displayedLink": "https://a.example › p"}]}

    def post(url, headers=None, json=None, timeout=None, allow_redirects=True):
        seen.update(headers or {})
        return R()

    monkeypatch.setattr(s.requests, "post", post)
    out = CliRunner().invoke(cli, ["search", "q", "--single", "--no-cache", "--no-pretty"])
    assert out.exit_code == 0, out.output
    assert seen["X-Search-Batches"] == "1"
    assert "[goto] https://a.example › p" in out.output
    assert f"fcrawl scrape {GOTO}a" in out.output  # no short id from this gateway: the ticket is the handle
    out = CliRunner().invoke(cli, ["search", "q", "--urls-only", "--no-cache", "--no-pretty"])
    assert GOTO + "a" in out.output  # --urls-only keeps tickets as URLs (feeds scrape)
    out = CliRunner().invoke(cli, ["search", "q", "--single", "--batches", "3"])
    assert out.exit_code != 0


def test_goto_resolve_command(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import resolve as rmod

    rc = tmp_path / ".fcrawlrc"
    rc.write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)
    calls = {}

    def fake(urls, wait=False):
        calls["urls"], calls["wait"] = urls, wait
        return {GOTO + "a": {"resolved": "https://a.real", "status": "ok"},
                GOTO + "b": {"resolved": None, "status": "cooldown"}}

    monkeypatch.setattr(rmod, "resolve_via_gateway", fake)
    out = CliRunner().invoke(cli, ["resolve", GOTO + "a", GOTO + "b", "https://plain", "--wait"])
    assert out.exit_code == 0, out.output
    assert calls == {"urls": [GOTO + "a", GOTO + "b"], "wait": True}
    assert "https://a.real" in out.output and "[goto pending]" in out.output and "not a goto ticket" in out.output


def test_goto_scrape_caches_under_real_url(monkeypatch, tmp_path):
    """A ticket is unique per search: the local cache must be keyed on the resolved URL."""
    from fcrawl.cli import cli
    from fcrawl.commands import scrape as sc
    from fcrawl.utils import cache as cache_mod

    rc = tmp_path / ".fcrawlrc"
    rc.write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cache_mod, "CACHE_DIR", tmp_path / "cache")
    ticket = GOTO + "zzz"
    real = "https://real.example/page"

    def fake_gateway(url, scrape_options, timeout, allow_jina, no_cache=False):
        from firecrawl.v2.types import Document, DocumentMetadata
        doc = Document(markdown="# hi " + "x" * 900, metadata=DocumentMetadata(
            title="t", url=real, sourceURL=real, gwProvider="firecrawl", gwResolvedFrom=url))
        return sc.TaggedResult(doc, provider="firecrawl")

    monkeypatch.setattr(sc, "scrape_with_gateway", fake_gateway)
    out = CliRunner().invoke(cli, ["scrape", ticket, "--save-temp"])
    assert out.exit_code == 0, out.output
    assert "Resolved:" in out.output and real in out.output
    from fcrawl.utils.cache import cache_key, read_cache
    opts = {"formats": ["markdown"], "article": False, "raw": False, "include_tags": None, "exclude_tags": None,
            "wait": None, "timeout": sc.DEFAULT_SCRAPE_TIMEOUT}
    assert read_cache("scrape", cache_key(real, opts)) is not None
    assert read_cache("scrape", cache_key(ticket, opts)) is None
    # scraping the real URL now hits the local cache
    out = CliRunner().invoke(cli, ["scrape", real, "--save-temp"])
    assert "Using cached result" in out.output and "from_cache=true" in out.output


def test_goto_direct_mode_redeem(monkeypatch):
    from fcrawl.utils import goto as g

    class R:
        def __init__(self, status, headers=None, text=""):
            self.status_code, self.headers, self.text = status, headers or {}, text

    monkeypatch.setattr(g.requests, "get", lambda *a, **k: R(302, {"Location": "https://real/x"}))
    assert g.direct_redeem(GOTO + "a") == ("https://real/x", None)
    monkeypatch.setattr(g.requests, "get", lambda *a, **k: R(200, text='<meta http-equiv="refresh" content="19;url=/goto?x">'))
    assert g.direct_redeem(GOTO + "a") == (None, 19)
    monkeypatch.setattr(g.requests, "get", lambda *a, **k: R(200, text="<html></html>"))
    assert g.direct_redeem(GOTO + "a") == (None, None)


# --- astra round 1 ---------------------------------------------------------------


def test_r1_client_google_host_rule():
    from fcrawl.utils.goto import is_google_host, is_goto

    assert is_goto("https://www.google.com./goto?url=1") and is_goto("https://news.google.com/goto/?url=1")
    assert not is_goto("https://google.bad.com/goto?url=1")
    assert is_google_host("google.com.tw") and not is_google_host("evilgoogle.com")


def test_r1_resolve_exit_code_on_failure(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import resolve as rmod

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rmod, "resolve_via_gateway", lambda urls, wait=False: {
        GOTO + "a": {"resolved": None, "status": "failed"}, GOTO + "b": {"resolved": None, "status": "cooldown"}})
    assert CliRunner().invoke(cli, ["resolve", GOTO + "a", GOTO + "b"]).exit_code == 1
    assert CliRunner().invoke(cli, ["resolve", GOTO + "a", "--json"]).exit_code == 1
    monkeypatch.setattr(rmod, "resolve_via_gateway", lambda urls, wait=False: {GOTO + "b": {"resolved": None, "status": "cooldown"}})
    assert CliRunner().invoke(cli, ["resolve", GOTO + "b"]).exit_code == 0


def test_r1_pretty_output_keeps_goto_marker(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import search as s

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)

    class R:
        status_code = 200

        def json(self):
            return {"credits": 1, "organic": [{"title": "A", "link": GOTO + "a", "snippet": "s", "position": 1, "gwGoto": True},
                                               {"title": "B", "link": GOTO + "b", "snippet": "s", "position": 2, "gwGoto": True,
                                                "displayedLink": "https://b.example › p"}]}

    monkeypatch.setattr(s.requests, "post", lambda *a, **k: R())
    out = CliRunner().invoke(cli, ["search", "q", "--no-cache", "--pretty"]).output
    assert "[goto #1]" in out and "[goto] https://b.example › p" in out


def test_r1_resolve_chunks_of_six(monkeypatch, tmp_path):
    from fcrawl.utils import goto as g

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)
    sizes = []

    class R:
        status_code = 200

        def __init__(self, urls):
            self._urls = urls

        def json(self):
            return {"urls": [{"url": u, "resolved": None, "status": "cooldown"} for u in self._urls]}

    def post(url, json=None, headers=None, timeout=None, allow_redirects=True):
        sizes.append((len(json["urls"]), timeout))
        return R(json["urls"])

    monkeypatch.setattr(g.requests, "post", post)
    out = g.resolve_via_gateway([GOTO + str(i) for i in range(14)])
    assert len(out) == 14 and [n for n, _ in sizes] == [6, 6, 2]


def test_r1_goto_unresolved_message_reaches_user():
    from fcrawl.utils.config import gateway_error_message

    exc = Exception("Unexpected error during scrape: Status code 502. goto_unresolved: the Google goto link could not be resolved yet - No additional error details provided.")
    assert gateway_error_message(exc).startswith("goto_unresolved: the Google goto link could not be resolved yet")


# --- astra round 2 ---------------------------------------------------------------


def test_r2_client_canonical_google_variants():
    from fcrawl.utils.goto import is_goto

    for u in ("https://www.google.com。/goto?url=1", "https://%67oogle.com/goto?url=1",
              "https://www.google.com%2e/goto?url=1", "https://ｇoogle.com/goto?url=1"):
        assert is_goto(u), u
    assert not is_goto("https://google.bad.com/goto?url=1")


def test_r2_resolve_transport_errors_are_handled(monkeypatch, tmp_path):
    import requests
    from fcrawl.cli import cli
    from fcrawl.utils import goto as g

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)

    def boom(*a, **k):
        raise requests.Timeout("slow")

    monkeypatch.setattr(g.requests, "post", boom)
    out = CliRunner().invoke(cli, ["resolve", GOTO + "a"])
    assert out.exit_code != 0 and "Timeout" in out.output and "Traceback" not in out.output
    # search --resolve still shows the results when resolving fails
    from fcrawl.commands import search as s

    class R:
        status_code = 200

        def json(self):
            return {"credits": 1, "organic": [{"title": "A", "link": GOTO + "a", "snippet": "s", "position": 1, "gwGoto": True}]}

    monkeypatch.setattr(s.requests, "post", lambda *a, **k: R())

    def timeout_resolve(urls, wait=False):
        raise RuntimeError("gateway resolve failed: Timeout: slow")  # what the helper raises on RequestException

    monkeypatch.setattr(s, "resolve_via_gateway", timeout_resolve)
    out = CliRunner().invoke(cli, ["search", "q", "--no-cache", "--no-pretty", "--resolve"])
    assert out.exit_code == 0, out.output
    assert "resolve failed" in out.output and "[goto #1]" in out.output and "Traceback" not in out.output


def test_r2_resolve_dedupes_before_chunking(monkeypatch, tmp_path):
    from fcrawl.utils import goto as g

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)
    sizes = []

    class R:
        status_code = 200

        def __init__(self, urls):
            self._urls = urls

        def json(self):
            return {"urls": [{"url": u, "resolved": None, "status": "cooldown"} for u in self._urls]}

    def post(url, json=None, headers=None, timeout=None, allow_redirects=True):
        sizes.append(len(json["urls"]))
        return R(json["urls"])

    monkeypatch.setattr(g.requests, "post", post)
    out = g.resolve_via_gateway([GOTO + "same"] * 7)
    assert sizes == [1] and len(out) == 1


def test_r2_old_cache_rows_get_goto_marker(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.utils import cache as cache_mod
    from fcrawl.utils.cache import cache_key, write_cache

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cache_mod, "CACHE_DIR", tmp_path / "cache")
    key = cache_key("oldq", {"engine": "serper", "limit": 20, "gl": "us", "hl": "en", "location": None})
    write_cache("search", key, {"results": [{"title": "T", "url": GOTO + "old", "description": "d", "position": 1}],
                                "elapsed": 0.1, "engine": "serper", "gl": "us", "hl": "en", "pages": 1, "location": None,
                                "extras": {}, "goto_expires_at": "2099-01-01T00:00:00+00:00"})
    out = CliRunner().invoke(cli, ["search", "oldq", "-l", "20", "--no-pretty"])
    assert out.exit_code == 0, out.output
    assert "[goto #1]" in out.output and f"fcrawl scrape {GOTO}old" in out.output


def test_r3_resolve_bad_response_body_is_handled(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.utils import goto as g

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)

    class R:
        status_code = 200

        def json(self):
            raise ValueError("not json")

    monkeypatch.setattr(g.requests, "post", lambda *a, **k: R())
    out = CliRunner().invoke(cli, ["resolve", GOTO + "a"])
    assert out.exit_code != 0 and "unexpected response" in out.output and "Traceback" not in out.output

    class R2:
        status_code = 200

        def json(self):
            return [1, 2]

    monkeypatch.setattr(g.requests, "post", lambda *a, **k: R2())
    with pytest.raises(RuntimeError):
        g.resolve_via_gateway([GOTO + "a"])


# --- astra round 4 ---------------------------------------------------------------


@pytest.mark.parametrize("body", [
    {"urls": [None]},
    {"urls": [{"resolved": "https://x", "status": "ok"}]},  # row without url
    {"urls": []},  # no answer for the ticket we asked about
    {"urls": [{"url": GOTO + "a", "status": "ok"}]},  # ok without a resolved URL
    {"urls": [{"url": GOTO + "a", "status": "weird", "resolved": None}]},
])
def test_r4_malformed_resolve_rows_are_errors(monkeypatch, tmp_path, body):
    from fcrawl.cli import cli
    from fcrawl.utils import goto as g

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)

    class R:
        status_code = 200

        def json(self):
            return body

    monkeypatch.setattr(g.requests, "post", lambda *a, **k: R())
    with pytest.raises(RuntimeError):
        g.resolve_via_gateway([GOTO + "a"])
    out = CliRunner().invoke(cli, ["resolve", "--json", GOTO + "a"])
    assert out.exit_code == 1, out.output
    assert "not_a_ticket" not in out.output and "Traceback" not in out.output


# --- astra round 5 ---------------------------------------------------------------


@pytest.mark.parametrize("body", [
    {"urls": [{"url": GOTO + "a", "status": "ok", "resolved": ""}]},  # empty resolution
    {"urls": [{"url": GOTO + "a", "status": "ok", "resolved": "   "}]},
    {"urls": [{"url": GOTO + "a", "status": "cooldown", "resolved": {}}]},  # non-ok with a value
    {"urls": [{"url": GOTO + "a", "status": "failed", "resolved": 123}]},
    {"urls": [{"url": GOTO + "a", "status": "failed", "resolved": None},
              {"url": GOTO + "a", "status": "ok", "resolved": "https://x"}]},  # answered twice
    {"urls": [{"url": GOTO + "a", "status": "ok", "resolved": "https://x"},
              {"url": GOTO + "zzz", "status": "ok", "resolved": "https://y"}]},  # unrequested
])
def test_r5_invalid_resolved_values_and_duplicate_rows_are_errors(monkeypatch, tmp_path, body):
    """#2/#3: an ok row needs a non-blank resolved string, a non-ok row must not carry one,
    and a ticket may be answered once and only if it was asked."""
    from fcrawl.cli import cli
    from fcrawl.utils import goto as g

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)

    class R:
        status_code = 200

        def json(self):
            return body

    monkeypatch.setattr(g.requests, "post", lambda *a, **k: R())
    with pytest.raises(RuntimeError):
        g.resolve_via_gateway([GOTO + "a"])
    out = CliRunner().invoke(cli, ["resolve", "--json", GOTO + "a"])
    assert out.exit_code == 1, out.output
    assert "not_a_ticket" not in out.output and "Traceback" not in out.output


def test_r5_missing_answers_checked_per_chunk(monkeypatch, tmp_path):
    """#3: an unsolicited answer for a later chunk's ticket in chunk 1 must not let an empty
    chunk-2 response pass the missing-answer check."""
    from fcrawl.utils import goto as g

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)
    tickets = [GOTO + f"t{i}" for i in range(7)]  # 6 + 1 -> two chunks
    calls = []

    class R:
        status_code = 200

        def __init__(self, rows):
            self.rows = rows

        def json(self):
            return {"urls": self.rows}

    def post(url, json=None, **kw):
        calls.append(list(json["urls"]))
        if len(calls) == 1:
            rows = [{"url": u, "status": "ok", "resolved": f"https://real/{i}"} for i, u in enumerate(json["urls"])]
            rows.append({"url": tickets[6], "status": "ok", "resolved": "https://real/sneaky"})
            return R(rows)
        return R([])

    monkeypatch.setattr(g.requests, "post", post)
    with pytest.raises(RuntimeError):
        g.resolve_via_gateway(tickets)
    assert len(calls) == 1 and calls[0] == tickets[:6]  # chunk 1 already rejected
    # honest two-chunk flow still works
    calls.clear()

    def honest(url, json=None, **kw):
        calls.append(list(json["urls"]))
        return R([{"url": u, "status": "ok", "resolved": f"https://real/{u[-2:]}"} for u in json["urls"]])

    monkeypatch.setattr(g.requests, "post", honest)
    out = g.resolve_via_gateway(tickets)
    assert len(calls) == 2 and set(out) == set(tickets) and all(v["status"] == "ok" for v in out.values())


def test_r6_client_is_goto_matches_gateway_path_normalization(monkeypatch, tmp_path):
    """Round 6: the client must call a dot-segment ticket a ticket (and send it to the
    gateway) instead of printing "not a goto ticket" and exiting 0."""
    from fcrawl.cli import cli
    from fcrawl.utils import goto as g

    assert g.path_canonical("/./goto") == g.path_canonical("/goto//..") == g.path_canonical("/%2e/goto") == "/goto"
    assert g.path_canonical("/about//../goto") == "/about/goto"
    tickets = ["https://www.google.com/./goto?url=x", "https://www.google.com/a/../goto?url=x",
               "https://www.google.com/goto//..?url=x"]
    assert all(g.is_goto(t) for t in tickets)
    assert not g.is_goto("https://www.google.com/about//../goto?url=x")

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)
    sent = []

    class R:
        status_code = 200

        def __init__(self, rows):
            self.rows = rows

        def json(self):
            return {"urls": self.rows}

    def post(url, json=None, **kw):
        sent.extend(json["urls"])
        return R([{"url": u, "status": "ok", "resolved": "https://real.example/p"} for u in json["urls"]])

    monkeypatch.setattr(g.requests, "post", post)
    out = CliRunner().invoke(cli, ["resolve", "--json", tickets[0]])
    assert out.exit_code == 0, out.output
    assert sent == [tickets[0]] and "not_a_ticket" not in out.output and "https://real.example/p" in out.output


# --- search round 2: short goto ids ------------------------------------------------


def _gw_rc(tmp_path, monkeypatch):
    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "fgw_x_t"}))
    monkeypatch.chdir(tmp_path)

def test_sr2_is_short_id_and_ticket_ref():
    from fcrawl.utils import goto as g

    assert g.is_short_id("g:7kq2mx") and g.is_ticket_ref("g:7kq2mx") and g.is_ticket_ref(GOTO + "a")
    for bad in ("g:7KQ2MX", "g:7kq2m", "g:0ooo11", "G:7kq2mx", "7kq2mx", "https://x/g:7kq2mx", None):
        assert not g.is_short_id(bad), bad
    assert not g.is_ticket_ref("https://example.com/")


def test_sr2_search_shows_scrape_hint_with_short_id(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import search as s
    from fcrawl.utils import cache as cache_mod

    _gw_rc(tmp_path, monkeypatch)
    monkeypatch.setattr(cache_mod, "CACHE_DIR", tmp_path / "cache")

    class R:
        status_code = 200

        def json(self):
            return {"credits": 2, "organic": [
                {"title": "Real", "link": "https://real.example/a", "snippet": "r", "position": 1},
                {"title": "A", "link": GOTO + "a", "snippet": "s", "position": 2, "gwGoto": True,
                 "gotoId": "g:7kq2mx", "displayedLink": "https://a.example › p"},
                {"title": "B", "link": GOTO + "b", "snippet": "s", "position": 3, "gwGoto": True,
                 "gotoId": "not-an-id"},
            ], "gw": {"gwEngine": "serper", "gwProvider": "serper", "gwGoto": True,
                      "gwGotoExpiresAt": "2099-01-01T00:00:00+00:00"}}

    monkeypatch.setattr(s.requests, "post", lambda *a, **k: R())
    out = CliRunner().invoke(cli, ["search", "q", "--no-pretty"])
    assert out.exit_code == 0, out.output
    assert "[goto] https://a.example › p" in out.output
    assert "→ fcrawl scrape g:7kq2mx" in out.output
    assert f"→ fcrawl scrape {GOTO}b" in out.output  # a bad id is ignored: the ticket is the handle
    assert GOTO + "a" not in out.output  # the 200-char ticket is not printed when there is an id
    # pretty output: same hint
    out = CliRunner().invoke(cli, ["search", "q", "--pretty"])
    assert out.exit_code == 0 and "fcrawl scrape g:7kq2mx" in out.output
    # --urls-only prints ids for goto rows, URLs for the rest (pipeable into scrape)
    out = CliRunner().invoke(cli, ["search", "q", "--urls-only", "--no-pretty"])
    assert out.output.splitlines()[-3:] == ["https://real.example/a", "g:7kq2mx", GOTO + "b"]
    # --json keeps the full ticket and adds gotoId
    out = CliRunner().invoke(cli, ["search", "q", "--json", "--no-cache"])
    rows = json.loads(out.output[out.output.index("{"):])["results"]
    assert rows[1]["url"] == GOTO + "a" and rows[1]["gotoId"] == "g:7kq2mx" and rows[1]["goto"] is True
    assert "gotoId" not in rows[2]
    # the cache entry stores the id
    out = CliRunner().invoke(cli, ["search", "q", "--urls-only", "--no-pretty"])
    assert "Using cached result" in out.output and "g:7kq2mx" in out.output


def test_sr2_search_resolve_uses_ids(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import search as s

    _gw_rc(tmp_path, monkeypatch)

    class R:
        status_code = 200

        def json(self):
            return {"credits": 2, "organic": [
                {"title": "A", "link": GOTO + "a", "snippet": "s", "position": 1, "gwGoto": True, "gotoId": "g:7kq2mx"},
                {"title": "B", "link": GOTO + "b", "snippet": "s", "position": 2, "gwGoto": True},
            ]}

    monkeypatch.setattr(s.requests, "post", lambda *a, **k: R())
    asked = {}

    def fake_resolve(urls, wait=False):
        asked["urls"] = list(urls)
        return {"g:7kq2mx": {"resolved": "https://a.real", "status": "ok", "ticket": GOTO + "a", "gotoId": "g:7kq2mx"},
                GOTO + "b": {"resolved": None, "status": "cooldown", "ticket": GOTO + "b", "gotoId": None}}

    monkeypatch.setattr(s, "resolve_via_gateway", fake_resolve)
    out = CliRunner().invoke(cli, ["search", "q", "--resolve", "--no-cache", "--no-pretty"])
    assert out.exit_code == 0, out.output
    assert asked["urls"] == ["g:7kq2mx", GOTO + "b"]  # id when there is one, else the ticket
    assert "https://a.real" in out.output and "[goto #2 pending]" in out.output
    assert "Resolved 1/2" in out.output


def test_sr2_resolve_via_gateway_rows_for_ids(monkeypatch, tmp_path):
    """Rows come back in input order; an id entry is answered with url=ticket, gotoId=id."""
    from fcrawl.utils import goto as g

    _gw_rc(tmp_path, monkeypatch)
    sent = []

    class R:
        status_code = 200

        def __init__(self, rows):
            self.rows = rows

        def json(self):
            return {"urls": self.rows}

    def post(url, json=None, **kw):
        sent.append(list(json["urls"]))
        return R([
            {"url": GOTO + "a", "gotoId": "g:7kq2mx", "resolved": "https://a.real", "status": "ok", "displayedLink": None},
            {"url": GOTO + "b", "gotoId": "g:p9z4rt", "resolved": None, "status": "cooldown", "displayedLink": None},
            {"url": "g:zzzzzz", "gotoId": "g:zzzzzz", "resolved": None, "status": "expired", "displayedLink": None},
        ])

    monkeypatch.setattr(g.requests, "post", post)
    out = g.resolve_via_gateway(["g:7kq2mx", GOTO + "b", "g:zzzzzz"])
    assert sent == [["g:7kq2mx", GOTO + "b", "g:zzzzzz"]]
    assert out["g:7kq2mx"] == {"resolved": "https://a.real", "status": "ok", "ticket": GOTO + "a", "gotoId": "g:7kq2mx"}
    assert out[GOTO + "b"] == {"resolved": None, "status": "cooldown", "ticket": GOTO + "b", "gotoId": "g:p9z4rt"}
    assert out["g:zzzzzz"] == {"resolved": None, "status": "expired", "ticket": None, "gotoId": "g:zzzzzz"}
    # a row about something else in that position is an error
    def bad(url, json=None, **kw):
        return R([{"url": GOTO + "other", "gotoId": "g:aaaaaa", "resolved": "https://x", "status": "ok"}])
    monkeypatch.setattr(g.requests, "post", bad)
    with pytest.raises(RuntimeError):
        g.resolve_via_gateway(["g:7kq2mx"])
    # wrong row count is an error
    def short(url, json=None, **kw):
        return R([])
    monkeypatch.setattr(g.requests, "post", short)
    with pytest.raises(RuntimeError):
        g.resolve_via_gateway(["g:7kq2mx"])


def test_sr2_resolve_command_accepts_ids(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import resolve as rmod

    _gw_rc(tmp_path, monkeypatch)
    calls = {}

    def fake(urls, wait=False):
        calls["urls"] = list(urls)
        return {"g:7kq2mx": {"resolved": "https://a.real", "status": "ok", "ticket": GOTO + "a", "gotoId": "g:7kq2mx"},
                "g:zzzzzz": {"resolved": None, "status": "expired", "ticket": None, "gotoId": "g:zzzzzz"}}

    monkeypatch.setattr(rmod, "resolve_via_gateway", fake)
    out = CliRunner().invoke(cli, ["resolve", "g:7kq2mx", "g:zzzzzz", "https://plain"])
    assert calls["urls"] == ["g:7kq2mx", "g:zzzzzz"]
    assert out.exit_code == 1, out.output  # expired counts as failed
    assert "https://a.real" in out.output and "[goto expired] g:zzzzzz" in out.output and "not a goto ticket" in out.output
    out = CliRunner().invoke(cli, ["resolve", "--json", "g:7kq2mx", "g:zzzzzz"])
    assert out.exit_code == 1 and '"gotoId": "g:7kq2mx"' in out.output and '"status": "expired"' in out.output
    # direct mode: ids are refused with a clear message, no gateway call
    (tmp_path / ".fcrawlrc").write_text(json.dumps({"firecrawl_api_key": "fc-x"}))
    calls.clear()
    out = CliRunner().invoke(cli, ["resolve", "g:7kq2mx"])
    assert out.exit_code != 0 and "gateway mode" in out.output and not calls


def test_sr2_scrape_short_id(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import scrape as sc
    from fcrawl.utils import cache as cache_mod

    _gw_rc(tmp_path, monkeypatch)
    monkeypatch.setattr(cache_mod, "CACHE_DIR", tmp_path / "cache")
    real = "https://real.example/page2"
    seen = []

    def fake_gateway(url, scrape_options, timeout, allow_jina, no_cache=False):
        from firecrawl.v2.types import Document, DocumentMetadata
        seen.append(url)
        doc = Document(markdown="# hi " + "x" * 900, metadata=DocumentMetadata(
            title="t", url=real, sourceURL=real, gwProvider="firecrawl", gwResolvedFrom=GOTO + "zzz"))
        return sc.TaggedResult(doc, provider="firecrawl")

    monkeypatch.setattr(sc, "scrape_with_gateway", fake_gateway)
    out = CliRunner().invoke(cli, ["scrape", "g:7kq2mx", "--save-temp"])
    assert out.exit_code == 0, out.output
    assert seen == ["g:7kq2mx"]  # passed through unchanged
    assert "Resolved: g:7kq2mx → " + real in out.output
    assert "goto-7kq2mx" in out.output  # the temp file is named after the id
    from fcrawl.utils.cache import cache_key, read_cache
    opts = {"formats": ["markdown"], "article": False, "raw": False, "include_tags": None, "exclude_tags": None,
            "wait": None, "timeout": sc.DEFAULT_SCRAPE_TIMEOUT}
    assert read_cache("scrape", cache_key(real, opts)) is not None
    assert read_cache("scrape", cache_key("g:7kq2mx", opts)) is None
    # expired id: the gateway's message is relayed with the re-run hint
    def expired(url, scrape_options, timeout, allow_jina, no_cache=False):
        raise RuntimeError("Failed to scrape. goto_expired: unknown or expired goto id; re-run the search - x")
    monkeypatch.setattr(sc, "scrape_with_gateway", expired)
    out = CliRunner().invoke(cli, ["scrape", "g:zzzzzz", "--no-cache"])
    assert out.exit_code != 0 and "goto_expired" in out.output and "Re-run" in out.output


def test_sr2_scrape_short_id_direct_mode_error(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import scrape as sc
    from fcrawl.utils import cache as cache_mod

    (tmp_path / ".fcrawlrc").write_text(json.dumps({"firecrawl_api_key": "fc-x"}))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cache_mod, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(sc, "scrape_with_firecrawl", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not be called")))
    out = CliRunner().invoke(cli, ["scrape", "g:7kq2mx", "--no-cache"])
    assert out.exit_code != 0 and "gateway mode" in out.output


# --- search round 2: engine, locale, date, tbs/since/news, tl= -------------------------


def test_sr2_parse_locale_and_cjk_auto():
    from fcrawl.commands.search import _parse_locale, has_cjk

    assert _parse_locale("zh-TW") == ("tw", "zh-tw", False)
    assert _parse_locale("zh_TW") == ("tw", "zh-tw", False)
    assert _parse_locale("zh-Hant") == ("tw", "zh-tw", False)
    assert _parse_locale("zh-Hans") == ("cn", "zh-cn", False)
    assert _parse_locale("ja-JP") == ("jp", "ja-jp", False)
    assert _parse_locale("en-GB") == ("gb", "en-gb", False)
    assert _parse_locale("en") == ("us", "en", False)
    assert _parse_locale(None) == ("us", "en", False)
    assert _parse_locale(None, "httpx AsyncClient") == ("us", "en", False)
    assert _parse_locale(None, "成功嶺 新訓 懇親") == ("tw", "zh-tw", True)
    assert _parse_locale(None, "Hyprland HDR 設定") == ("tw", "zh-tw", True)
    assert _parse_locale(None, "東京 ラーメン") == ("tw", "zh-tw", True)  # any CJK script -> TW default
    assert _parse_locale("en-US", "成功嶺") == ("us", "en-us", False)  # explicit wins
    assert has_cjk("abc") is False and has_cjk("中") and has_cjk("한") and has_cjk("ア")


def test_sr2_since_to_tbs_and_iso_date():
    from fcrawl.commands.search import iso_date, since_to_tbs

    assert since_to_tbs(None) is None
    assert since_to_tbs("1d") == "qdr:d" and since_to_tbs("1w") == "qdr:w" and since_to_tbs("1m") == "qdr:m"
    assert since_to_tbs("1y") == "qdr:y"
    t = since_to_tbs("7d")
    assert t.startswith("cdr:1,cd_min:") and t.endswith(",cd_max:")
    with pytest.raises(click.BadParameter):
        since_to_tbs("week")
    with pytest.raises(click.BadParameter):
        since_to_tbs("0d")
    assert iso_date("Jun 11, 2026") == "2026-06-11"
    assert iso_date("June 11, 2026") == "2026-06-11"
    assert iso_date("11 Jun 2026") == "2026-06-11"
    assert iso_date("2026年6月11日") == "2026-06-11"
    assert iso_date("2026-06-11") == "2026-06-11"
    assert iso_date("3 days ago") == "3 days ago"
    assert iso_date("") is None and iso_date(None) is None


def test_sr2_search_sends_tbs_news_engine_and_locale(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import search as s

    _gw_rc(tmp_path, monkeypatch)
    sent = []

    class R:
        status_code = 200

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    def post(url, headers=None, json=None, timeout=None, allow_redirects=True):
        sent.append(json)
        # a round-2 gateway echoes the engine and the type it honoured
        return R({"credits": 2, "searchParameters": {"type": json.get("type", "search")},
                  "organic": [{"title": "A", "link": "https://a.example/x", "snippet": "s", "position": 1,
                               "date": "Jun 11, 2026"}],
                  "gw": {"gwEngine": json.get("engine", "serper"), "gwProvider": json.get("engine", "serper")}})

    monkeypatch.setattr(s.requests, "post", post)
    out = CliRunner().invoke(cli, ["search", "成功嶺 新訓", "--no-cache", "--no-pretty", "--since", "1w", "--news",
                                   "--engine", "firecrawl", "--debug"])
    assert out.exit_code == 0, out.output
    body = sent[-1]
    assert body["gl"] == "tw" and body["hl"] == "zh-tw" and body["tbs"] == "qdr:w" and body["type"] == "news"
    assert body["engine"] == "firecrawl"
    assert "· 2026-06-11" in out.output  # the date, ISO
    assert "auto: CJK query" in out.output  # --debug shows the applied locale
    # explicit locale, plain web search: no type/engine/tbs keys
    out = CliRunner().invoke(cli, ["search", "成功嶺", "-L", "en-US", "--no-cache", "--no-pretty"])
    body = sent[-1]
    assert body["gl"] == "us" and body["hl"] == "en-us" and "type" not in body and "engine" not in body and "tbs" not in body
    # --tbs and --since together is an error; bad --tbs is an error
    assert CliRunner().invoke(cli, ["search", "q", "--tbs", "qdr:d", "--since", "1d"]).exit_code != 0
    assert CliRunner().invoke(cli, ["search", "q", "--tbs", "qdr:d; rm"]).exit_code != 0
    # --engine firecrawl needs gateway mode
    (tmp_path / ".fcrawlrc").write_text(json.dumps({"serper_api_key": "sk"}))
    out = CliRunner().invoke(cli, ["search", "q", "--engine", "firecrawl", "--no-cache"])
    assert out.exit_code != 0 and "gateway mode" in out.output


def test_sr2_search_shows_fallback_engine(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import search as s
    from fcrawl.utils import cache as cache_mod

    _gw_rc(tmp_path, monkeypatch)
    monkeypatch.setattr(cache_mod, "CACHE_DIR", tmp_path / "cache")

    class R:
        status_code = 200

        def json(self):
            return {"credits": 2, "organic": [
                {"title": "F0", "link": "https://fc.example/0", "snippet": "d0", "position": 1,
                 "displayedLink": "https://fc.example › 0", "gwGoto": False, "date": "2026年6月1日"}],
                    "gw": {"gwEngine": "firecrawl", "gwProvider": "firecrawl", "gwSerperError": "503 pool_exhausted"}}

    monkeypatch.setattr(s.requests, "post", lambda *a, **k: R())
    out = CliRunner().invoke(cli, ["search", "q", "--no-pretty"])
    assert out.exit_code == 0, out.output
    assert "Engine: firecrawl (Serper failed: 503 pool_exhausted)" in out.output
    assert "· 2026-06-01" in out.output
    out = CliRunner().invoke(cli, ["search", "q", "--json"])
    data = json.loads(out.output[out.output.index("{"):])
    assert data["engine"] == "firecrawl" and data["meta"]["serper_error"] == "503 pool_exhausted"
    assert data["meta"]["from_cache"] is True  # the cache entry remembered the engine
    out = CliRunner().invoke(cli, ["search", "q", "--debug", "--no-pretty"])
    assert "Firecrawl search" in out.output and "503 pool_exhausted" in out.output


def test_sr2_strip_translate_param_in_scrape(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import scrape as sc
    from fcrawl.utils import cache as cache_mod
    from fcrawl.utils import goto as g

    assert g.strip_translate_param("https://www.reddit.com/r/x/comments/1/t/?tl=zh-hant") == "https://www.reddit.com/r/x/comments/1/t/"
    assert g.strip_translate_param("https://www.reddit.com/r/x/?a=1&tl=zh-hant") == "https://www.reddit.com/r/x/?a=1"
    assert g.strip_translate_param("https://example.com/?tl=zh-hant") == "https://example.com/?tl=zh-hant"
    _gw_rc(tmp_path, monkeypatch)
    monkeypatch.setattr(cache_mod, "CACHE_DIR", tmp_path / "cache")
    seen = []

    def fake_gateway(url, scrape_options, timeout, allow_jina, no_cache=False):
        from firecrawl.v2.types import Document, DocumentMetadata
        seen.append(url)
        doc = Document(markdown="# hi " + "x" * 900, metadata=DocumentMetadata(title="t", url=url, sourceURL=url,
                                                                              gwProvider="firecrawl"))
        return sc.TaggedResult(doc, provider="firecrawl")

    monkeypatch.setattr(sc, "scrape_with_gateway", fake_gateway)
    out = CliRunner().invoke(cli, ["scrape", "https://www.reddit.com/r/x/comments/1/t/?tl=zh-hant", "--save-temp"])
    assert out.exit_code == 0, out.output
    assert seen == ["https://www.reddit.com/r/x/comments/1/t/"]
    # the original URL is now a local cache hit
    out = CliRunner().invoke(cli, ["scrape", "https://www.reddit.com/r/x/comments/1/t/", "--save-temp"])
    assert "Using cached result" in out.output



# --- search round 2, astra round 1 ------------------------------------------------------


def test_sr2r1_old_gateway_ignoring_engine_or_news_is_an_error(monkeypatch, tmp_path):
    """#8: the deployed gateway (main today) ignores engine/type. The client must not
    report what it asked for as what it got."""
    from fcrawl.cli import cli
    from fcrawl.commands import search as s

    _gw_rc(tmp_path, monkeypatch)

    class R:
        status_code = 200

        def json(self):  # main's shape: gwProvider only, searchParameters without type
            return {"credits": 2, "searchParameters": {"q": "q", "gl": "us", "hl": "en", "num": 10},
                    "organic": [{"title": "A", "link": "https://a.example/x", "snippet": "s", "position": 1}],
                    "gw": {"gwProvider": "serper", "gwCached": False, "gwBatches": 2}}

    monkeypatch.setattr(s.requests, "post", lambda *a, **k: R())
    out = CliRunner().invoke(cli, ["search", "q", "--engine", "firecrawl", "--no-cache", "--no-pretty"])
    assert out.exit_code != 0 and "does not support --engine firecrawl" in out.output
    out = CliRunner().invoke(cli, ["search", "q", "--news", "--no-cache", "--no-pretty"])
    assert out.exit_code != 0 and "does not support --news" in out.output
    # a plain search against main still works and reports serper (from gwProvider)
    out = CliRunner().invoke(cli, ["search", "q", "--no-cache", "--json"])
    assert out.exit_code == 0, out.output
    assert json.loads(out.output[out.output.index("{"):])["engine"] == "serper"


def test_sr2r1_cached_listing_with_ids_expires(monkeypatch, tmp_path):
    """#2 (client side): a cached listing whose g: ids are past the gateway's expiry is not
    served from the local cache; the gateway is asked again."""
    from fcrawl.cli import cli
    from fcrawl.commands import search as s
    from fcrawl.utils import cache as cache_mod

    _gw_rc(tmp_path, monkeypatch)
    monkeypatch.setattr(cache_mod, "CACHE_DIR", tmp_path / "cache")
    calls = {"n": 0}
    expires = {"at": "2099-01-01T00:00:00+00:00"}

    class R:
        status_code = 200

        def __init__(self, page):
            self.page = page

        def json(self):
            if self.page > 1:
                return {"credits": 1, "organic": []}
            calls["n"] += 1
            return {"credits": 2, "organic": [
                {"title": "A", "link": GOTO + "a", "snippet": "s", "position": 1, "gwGoto": True, "gotoId": f"g:7kq2m{calls['n'] + 1}"}],
                    "gw": {"gwEngine": "serper", "gwProvider": "serper", "gwGoto": True, "gwGotoExpiresAt": expires["at"]}}

    monkeypatch.setattr(s.requests, "post", lambda url, headers=None, json=None, timeout=None, allow_redirects=True: R(json["page"]))
    out = CliRunner().invoke(cli, ["search", "q", "--urls-only", "--no-pretty"])
    assert out.exit_code == 0 and "g:7kq2m2" in out.output and calls["n"] == 1
    out = CliRunner().invoke(cli, ["search", "q", "--urls-only", "--no-pretty"])
    assert "Using cached result" in out.output and calls["n"] == 1  # still valid: cache
    # rewrite the cache entry's expiry into the past (what a 3-hour-old entry looks like)
    for path, data in cache_mod.iter_cache("search"):
        data["goto_expires_at"] = "2026-01-01T00:00:00+00:00"
        path.write_text(json.dumps(data))
    out = CliRunner().invoke(cli, ["search", "q", "--urls-only", "--no-pretty"])
    assert out.exit_code == 0 and "Using cached result" not in out.output and calls["n"] == 2
    assert "g:7kq2m3" in out.output
    # a listing without tickets is served from cache regardless
    class R2:
        status_code = 200

        def __init__(self, page):
            self.page = page

        def json(self):
            if self.page > 1:
                return {"credits": 1, "organic": []}
            calls["n"] += 1
            return {"credits": 2, "organic": [{"title": "A", "link": "https://a.example/", "snippet": "s", "position": 1}],
                    "gw": {"gwEngine": "serper", "gwProvider": "serper", "gwGoto": False}}
    monkeypatch.setattr(s.requests, "post", lambda url, headers=None, json=None, timeout=None, allow_redirects=True: R2(json["page"]))
    CliRunner().invoke(cli, ["search", "plain", "--no-pretty"])
    for path, data in cache_mod.iter_cache("search"):
        if data.get("results") and data["results"][0]["url"] == "https://a.example/":
            data["goto_expires_at"] = "2026-01-01T00:00:00+00:00"  # ignored: no tickets
            path.write_text(json.dumps(data))
    n = calls["n"]
    out = CliRunner().invoke(cli, ["search", "plain", "--no-pretty"])
    assert "Using cached result" in out.output and calls["n"] == n


def test_sr2r2_listing_expiry_rules(monkeypatch, tmp_path):
    """Round 2: (a) an entry with tickets and no expiry stamp is never served (its age cannot
    be established); (b) a page from an older gateway (gwFetchedAt only) expires 2 h after
    the GATEWAY fetched it, not after we did; (c) a multi-page listing keeps the earliest
    expiry; (d) a cache hit on a modern gateway is accepted under --engine firecrawl."""
    from datetime import timedelta

    from fcrawl.cli import cli
    from fcrawl.commands import search as s
    from fcrawl.utils import cache as cache_mod
    from fcrawl.utils.cache import cache_key, write_cache

    _gw_rc(tmp_path, monkeypatch)
    monkeypatch.setattr(cache_mod, "CACHE_DIR", tmp_path / "cache")
    # (a)
    key = cache_key("oldq2", {"engine": "serper", "limit": 20, "gl": "us", "hl": "en", "location": None})
    write_cache("search", key, {"results": [{"title": "T", "url": GOTO + "old", "description": "d", "position": 1}],
                                "elapsed": 0.1, "engine": "serper", "gl": "us", "hl": "en", "pages": 1, "location": None, "extras": {}})
    monkeypatch.setattr(s.requests, "post", lambda *a, **k: (_ for _ in ()).throw(s.requests.ConnectionError("no gw")))
    out = CliRunner().invoke(cli, ["search", "oldq2", "-l", "20", "--no-pretty"])
    assert "Using cached result" not in out.output and out.exit_code != 0
    # helper contracts
    assert s.page_goto_expiry({"gwGotoExpiresAt": "2030-01-01T00:00:00+00:00"}) == "2030-01-01T00:00:00+00:00"
    assert s.page_goto_expiry({"gwFetchedAt": "2030-01-01T00:00:00+00:00"}) == "2030-01-01T02:00:00+00:00"
    assert s.page_goto_expiry({"gwProvider": "serper"}) is None
    assert s.min_expiry("unset", "2030-01-01T00:00:00+00:00") == "2030-01-01T00:00:00+00:00"
    assert s.min_expiry("2030-01-01T00:00:00+00:00", "2029-01-01T00:00:00+00:00") == "2029-01-01T00:00:00+00:00"
    assert s.min_expiry("2030-01-01T00:00:00+00:00", None) is None
    assert s.min_expiry(None, "2030-01-01T00:00:00+00:00") is None
    # (b)+(c): page 1 modern (expires 2099), page 2 from an old-gateway cache fetched 110 min ago
    old_fetch = (datetime.now(timezone.utc) - timedelta(minutes=110)).isoformat(timespec="seconds")

    class R:
        status_code = 200

        def __init__(self, page):
            self.page = page

        def json(self):
            if self.page == 1:
                return {"credits": 2, "organic": [{"title": "A", "link": GOTO + "a", "snippet": "s", "position": 1,
                                                   "gwGoto": True, "gotoId": "g:7kq2ma"}],
                        "gw": {"gwEngine": "serper", "gwProvider": "serper", "gwGoto": True,
                               "gwGotoExpiresAt": "2099-01-01T00:00:00+00:00"}}
            return {"credits": 1, "organic": [{"title": "B", "link": GOTO + "b", "snippet": "s", "position": 1}],
                    "gw": {"gwProvider": "cache", "gwCached": True, "gwFetchedAt": old_fetch}}

    monkeypatch.setattr(s.requests, "post", lambda url, headers=None, json=None, timeout=None, allow_redirects=True: R(json["page"]))
    out = CliRunner().invoke(cli, ["search", "mixed", "-l", "2", "--urls-only", "--no-pretty"])
    assert out.exit_code == 0 and "g:7kq2ma" in out.output and GOTO + "b" in out.output
    entry = next(d for _, d in cache_mod.iter_cache("search") if d and d["results"][0].get("gotoId") == "g:7kq2ma")
    exp = datetime.fromisoformat(entry["goto_expires_at"])
    assert exp - datetime.now(timezone.utc) < timedelta(minutes=11)  # page 2's: 2 h after ITS fetch, 10 min left
    assert s.listing_still_usable(entry) is True  # 10 min left, outside the 5-minute margin
    entry["goto_expires_at"] = (datetime.now(timezone.utc) + timedelta(minutes=4)).isoformat(timespec="seconds")
    assert s.listing_still_usable(entry) is False
    # (d): a cache hit filled by Serper is a fine answer to --engine firecrawl on a modern gateway

    class Hit:
        status_code = 200

        def json(self):
            return {"credits": 0, "organic": [{"title": "A", "link": "https://a.example/", "snippet": "s", "position": 1}],
                    "gw": {"gwProvider": "cache", "gwCached": True, "gwEngine": "serper", "gwType": "search",
                           "gwFetchedAt": old_fetch}}

    monkeypatch.setattr(s.requests, "post", lambda *a, **k: Hit())
    out = CliRunner().invoke(cli, ["search", "shared", "--engine", "firecrawl", "--no-cache", "--json"])
    assert out.exit_code == 0, out.output
    assert json.loads(out.output[out.output.index("{"):])["engine"] == "serper"


def test_sr2r2_firecrawl_answer_stops_pagination(monkeypatch, tmp_path):
    """Round 2: Firecrawl has no pages; 3 results for -l 5 are returned, page 2 is never asked."""
    from fcrawl.cli import cli
    from fcrawl.commands import search as s

    _gw_rc(tmp_path, monkeypatch)
    pages = []

    class R:
        status_code = 200

        def __init__(self, page):
            self.page = page

        def json(self):
            if self.page > 1:
                raise AssertionError("page 2 must not be requested")
            return {"credits": 2, "organic": [{"title": f"F{i}", "link": f"https://fc.example/{i}", "snippet": "s",
                                               "position": i + 1} for i in range(3)],
                    "gw": {"gwEngine": "firecrawl", "gwProvider": "firecrawl", "gwType": "search", "gwGoto": False,
                           "gwSerperError": "503 pool_exhausted"}}

    def post(url, headers=None, json=None, timeout=None, allow_redirects=True):
        pages.append(json["page"])
        return R(json["page"])

    monkeypatch.setattr(s.requests, "post", post)
    out = CliRunner().invoke(cli, ["search", "short", "-l", "5", "--no-cache", "--urls-only", "--no-pretty"])
    assert out.exit_code == 0, out.output
    assert pages == [1] and out.output.count("https://fc.example/") == 3
    assert "Engine: firecrawl (Serper failed: 503 pool_exhausted)" in out.output


def test_debug_shows_adaptive_batch_mode(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import search as s

    _gw_rc(tmp_path, monkeypatch)

    class R:
        status_code = 200

        def json(self):
            return {"credits": 1, "organic": [{"title": "A", "link": "https://a.example/x", "snippet": "s", "position": 1}],
                    "gw": {"gwEngine": "serper", "gwProvider": "serper", "gwBatches": 1, "gwBatchMode": "auto-1"}}

    monkeypatch.setattr(s.requests, "post", lambda *a, **k: R())
    out = CliRunner().invoke(cli, ["search", "q", "--debug", "--no-cache", "--no-pretty"])
    assert out.exit_code == 0, out.output
    assert "1 (auto-1)" in out.output and "page 1" in out.output
    # a Firecrawl answer has no Serper batches row
    class RF:
        status_code = 200

        def json(self):
            return {"credits": 2, "organic": [{"title": "A", "link": "https://a.example/x", "snippet": "s", "position": 1}],
                    "gw": {"gwEngine": "firecrawl", "gwProvider": "firecrawl", "gwBatches": 1, "gwSerperError": "503 pool_exhausted"}}
    monkeypatch.setattr(s.requests, "post", lambda *a, **k: RF())
    out = CliRunner().invoke(cli, ["search", "q2", "--debug", "--no-cache", "--no-pretty"])
    assert out.exit_code == 0 and "Serper batches" not in out.output


def test_r1_urls_only_wins_over_pretty_and_gateway_timeout(monkeypatch, tmp_path):
    from fcrawl.cli import cli
    from fcrawl.commands import search as s

    _gw_rc(tmp_path, monkeypatch)
    seen = {}

    class R:
        status_code = 200

        def json(self):
            return {"credits": 1, "organic": [
                {"title": "A", "link": GOTO + "a", "snippet": "s", "position": 1, "gwGoto": True, "gotoId": "g:7kq2mx"},
                {"title": "B", "link": "https://b.example/", "snippet": "s", "position": 2}],
                    "gw": {"gwEngine": "serper", "gwProvider": "serper", "gwGoto": True,
                           "gwGotoExpiresAt": "2099-01-01T00:00:00+00:00"}}

    def post(url, headers=None, json=None, timeout=None, allow_redirects=True):
        seen["timeout"] = timeout
        return R()
    monkeypatch.setattr(s.requests, "post", post)
    out = CliRunner().invoke(cli, ["search", "q", "--urls-only", "--pretty", "--no-cache"])
    assert out.exit_code == 0, out.output
    lines = [l for l in out.output.splitlines() if l and not l.startswith(("Found", "⠋", "fcrawl resolve"))]
    assert lines[-2:] == ["g:7kq2mx", "https://b.example/"]
    assert "Search Results" not in out.output and "→ fcrawl scrape" not in out.output
    assert seen["timeout"] == s.SEARCH_GATEWAY_TIMEOUT == 65

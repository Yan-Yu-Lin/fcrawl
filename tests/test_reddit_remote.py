"""Reddit CLI with all egress intercepted at requests.Session.request."""
import json

import pytest
import requests
from click.testing import CliRunner

from fcrawl.commands.reddit import reddit
from fcrawl.utils import cache, config, reddit_client, remote


@pytest.fixture
def rpc(monkeypatch, tmp_path):
    cfg = {"api_url": "https://fcrawl.arthurlin.dev", "gateway_token": "private", "cache_ttl_days": 1}
    for module in (config, reddit_client, remote):
        monkeypatch.setattr(module, "load_config", lambda: cfg)
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("SERPER_API_KEY", "must-not-use")
    queue, calls = [], []

    def request(session, method, url, **kw):
        assert method.lower() == "post" and url in (
            "https://fcrawl.arthurlin.dev/gw/reddit", "https://fcrawl.arthurlin.dev/gw/search",
        )
        assert kw["allow_redirects"] is False and kw["timeout"] > 0
        assert kw["headers"]["Authorization"] == "Bearer private"
        assert "X-API-KEY" not in kw["headers"]
        calls.append((url.split(".dev")[1], kw["json"]))
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        r = requests.Response()
        r.status_code, data = item if isinstance(item, tuple) else (200, item)
        r._content = json.dumps(data).encode()
        r.headers["Location"] = "https://outside.example/post"
        return r

    monkeypatch.setattr(requests.Session, "request", request)
    return queue, calls


def invoke(*args):
    result = CliRunner().invoke(reddit, [*args, "--json", "--no-pretty"])
    assert result.exit_code == 0, (result.output, result.exception)
    return json.loads(result.stdout)


def archive(*items):
    return {"result": {"data": list(items)}}


def test_json_query_and_cursor(rpc):
    queue, calls = rpc
    queue.append({"result": {"data": {"children": [{"kind": "t3", "data": {"id": "abc"}}], "after": "t3_next"}}})
    out = invoke("search", "news", "-s", "python", "-u", "tester", "--after", "t3_prev")
    assert out["results"][0]["id"] == "abc" and out["meta"]["next_after"] == "t3_next"
    params = calls[0][1]["params"]
    assert params["q"] == "author:tester news" and params["after"] == "t3_prev"
    assert params["restrict_sr"] == "on" and calls[0][1]["path"] == "r/python/search"


def test_search_billed_once_then_archive_enrichment_and_snippets(rpc):
    queue, calls = rpc
    queue.extend([{"blocked": True}, {"organic": [
        {"link": "https://notreddit.com/r/x/comments/evil123"},
        {"link": "https://reddit.com/r/python/comments/abc123/post"},
        {"link": "https://redd.it/abc123"},
        {"link": "https://redd.it/def456", "snippet": "backup"},
    ]}, archive({"id": "abc123", "title": "enriched", "subreddit": "python"})])
    out = invoke("search", "help")
    assert [r["id"] for r in out["results"]] == ["abc123", "def456"]
    assert out["results"][0]["title"] == "enriched" and out["results"][1]["selftext"] == "backup"
    assert [route for route, body in calls] == ["/gw/reddit", "/gw/search", "/gw/reddit"]
    assert calls[1][1]["q"] == "help Reddit"
    assert calls[2][1]["params"]["ids"] == "abc123,def456"


def test_empty_serper_does_not_charge_again(rpc):
    queue, calls = rpc
    queue.extend([{"blocked": True}, {"organic": []}])
    assert reddit_client.RedditClient().get("search", {"q": "topic"})["data"]["children"] == []
    assert [route for route, _ in calls].count("/gw/search") == 1


def test_scoped_author_falls_back_to_title_without_serper(rpc):
    queue, calls = rpc
    queue.extend([{"blocked": True}, (502, {"error": "query unavailable"}), archive({"id": "abc"})])
    assert invoke("search", "word", "-u", "someone", "-s", "test")["results"][0]["id"] == "abc"
    assert [route for route, _ in calls] == ["/gw/reddit"] * 3
    params = calls[-1][1]["params"]
    assert (params["author"], params["subreddit"], params["title"]) == ("someone", "test", "word")


def test_share_tree_and_offline_cache(rpc):
    queue, calls = rpc
    url = "https://www.reddit.com/r/xyz/s/ABC?tracking=secret"
    reply = {"kind": "t1", "data": {"body": "reply"}}
    queue.extend([{"result": "/comments/abc123"}, {"blocked": True}, archive({"id": "abc123"}),
                  archive({"kind": "t1", "data": {"body": "parent", "replies": {"data": {"children": [reply]}}}})])
    out = invoke("post", url, "--limit", "0")
    assert out["comments"][0]["replies"][0]["body"] == "reply"
    assert calls[0][1]["path"] == "/r/xyz/s/ABC" and calls[1][1]["path"] == "comments/abc123"
    assert calls[-1][1]["path"] == "/api/comments/tree" and 0 < calls[-1][1]["params"]["limit"] <= 500
    calls.clear()
    assert invoke("post", url, "--limit", "0", "--cache-only")["meta"]["from_cache"]
    miss = CliRunner().invoke(reddit, ["post", "/r/xyz/s/unknown", "--cache-only"])
    assert miss.exit_code != 0 and not calls


def test_reddit_short_id_no_comments_skips_tree(rpc):
    queue, calls = rpc
    queue.extend([{"blocked": True}, archive({"id": "abc123"})])
    out = invoke("post", "https://redd.it/abc123", "--no-comments")
    assert out["post"]["id"] == "abc123" and not out["comments"]
    assert [body["path"] for _, body in calls] == ["comments/abc123", "/api/posts/ids"]


def test_subreddit_and_user_fallbacks(rpc):
    queue, calls = rpc
    queue.extend([{"blocked": True}, archive({"display_name": "python"}),
                  {"blocked": True}, archive({"id": "a", "score": 2}, {"id": "b", "score": 10}),
                  {"blocked": True}, archive({"author": "test", "post_karma": 8}),
                  {"blocked": True}, archive({"id": "p", "created_utc": 11}),
                  archive({"id": "c", "created_utc": 22})])
    assert invoke("subreddit", "python", "--about")["subreddit"]["name"] == "python"
    assert invoke("subreddit", "python", "--sort", "top")["results"][0]["id"] == "b"
    out = invoke("user", "test")
    assert out["profile"]["link_karma"] == 8
    assert [item["type"] for item in out["activity"]] == ["comment", "post"]
    assert calls[-1][1]["path"] == "/api/comments/search"


@pytest.mark.parametrize("failure", [requests.Timeout("private"), (307, {}), (403, {}), (429, {"code": "personal_quota"})])
def test_gateway_errors_not_treated_as_provider_block(rpc, failure):
    queue, calls = rpc
    queue.append(failure)
    with pytest.raises(RuntimeError) as exc:
        reddit_client.RedditClient().get("search", {"q": "topic"})
    assert "private" not in str(exc.value) and [route for route, _ in calls] == ["/gw/reddit"]


def test_share_rejects_foreign_destination(rpc):
    queue, calls = rpc
    queue.append({"result": "https://evil.example/reddit.com/comments/abc123"})
    result = CliRunner().invoke(reddit, ["post", "https://old.reddit.com/u/name/s/abc"])
    assert result.exit_code != 0 and [body["op"] for _, body in calls] == ["share"]


def test_direct_mode_still_reads_public_json(monkeypatch):
    monkeypatch.setattr(reddit_client, "load_config", lambda: {"gateway_token": ""})

    def get(session, url, **kw):
        assert url == "https://www.reddit.com/r/python/hot.json" and kw["params"]["raw_json"] == 1
        r = requests.Response()
        r.status_code = 200
        r._content = b'{"data":{"children":[],"after":"t3_next"}}'
        return r

    monkeypatch.setattr(requests.Session, "get", get)
    assert reddit_client.RedditClient().get("r/python/hot")["data"]["after"] == "t3_next"

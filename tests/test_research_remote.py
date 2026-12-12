"""All CLI research I/O is confined to the configured gateway, even on failure."""
import json

import pytest
import requests
from click.testing import CliRunner

from fcrawl.cli import cli
from fcrawl.utils import cache

GATEWAY = "https://fcrawl.arthurlin.dev"
PDF = b"%PDF-1.7\n\xff\xfe\n%%EOF"


def reply(status, data, mime="application/json"):
    response = requests.Response()
    response.status_code = status
    response.headers["Content-Type"] = mime
    response._content = data if isinstance(data, bytes) else json.dumps(data).encode()
    return response


@pytest.fixture
def gateway(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.delenv("FCRAWL_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_URL", raising=False)
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-unused")
    monkeypatch.setenv("SERPER_API_KEY", "unused-serper")
    (tmp_path / ".fcrawlrc").write_text(json.dumps({"api_url": GATEWAY, "gateway_token": "fgw_test"}))
    calls, replies = [], []

    def request(self, method, url, **kw):
        calls.append((url, kw.get("json")))
        assert method.upper() == "POST" and kw["allow_redirects"] is False
        assert url in {GATEWAY + path for path in ("/gw/research", "/gw/pdf", "/gw/search")}
        if url.endswith("/gw/search"):
            assert kw["headers"]["X-API-KEY"] == "fgw_test"
        else:
            assert kw["headers"]["Authorization"] == "Bearer fgw_test"
        assert "unused" not in str(kw)
        response = replies.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(requests.Session, "request", request)
    return calls, replies


def run(*args):
    return CliRunner().invoke(cli, args)


def test_dev_preserves_filters_and_cache(gateway):
    calls, replies = gateway
    replies.append(reply(200, {"success": True, "results": [{"url": "https://docs.example/", "type": "issue"}]}))
    args = ("dev", "parser", "-r", "astral-sh/uv", "-t", "issue", "--min-stars", "0", "--urls-only")
    for more in ((), ("--cache-only",)):
        result = run(*args, *more)
        assert result.exit_code == 0 and "https://docs.example/" in result.output
    assert calls == [(GATEWAY + "/gw/research", {"op": "dev", "query": "parser", "k": 10, "passages": 1,
                                               "repos": ["astral-sh/uv"], "types": ["issue"], "min_stars": 0})]


@pytest.mark.parametrize("args", [("dev", "parser"), ("papers", "show", "pmid:123"),
                                  ("papers", "q", "--engine", "scholar")])
@pytest.mark.parametrize("error", [reply(401, {}), reply(307, {}), requests.Timeout("sensitive")])
def test_no_direct_fallback_or_replay(gateway, args, error):
    calls, replies = gateway
    replies.append(error)
    result = run(*args)
    assert result.exit_code != 0 and isinstance(result.exception, SystemExit)
    assert len(calls) == 1 and "sensitive" not in result.output


def test_scholar_retries_only_explicit_pre_dispatch_rejection(gateway, monkeypatch):
    calls, replies = gateway
    monkeypatch.setattr("time.sleep", lambda delay: None)
    replies.extend([reply(503, {"code": "pool_busy", "details": {"dispatched": False}}),
                    reply(200, {"organic": [], "gw": {"gwType": "scholar", "gwCreditsUsed": 1}})])
    result = run("papers", "q", "-e", "scholar", "--json")
    assert json.loads(result.stdout)["meta"]["scholarCredits"] == 1
    assert len(calls) == 2 and calls[0] == calls[1]


def test_arxiv_pdf_needs_no_metadata_or_scholar(gateway, tmp_path):
    calls, replies = gateway
    replies.append(reply(200, PDF, "application/pdf"))
    result = run("papers", "pdf", "arXiv:1706.03762v2", "-o", "work.pdf", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["scholarCredits"] == 0
    assert calls == [(GATEWAY + "/gw/pdf", {"url": "https://arxiv.org/pdf/1706.03762v2"})]
    assert (tmp_path / "work.pdf").read_bytes() == PDF


def test_public_pdf_fallback_via_s2(gateway, tmp_path):
    calls, replies = gateway
    url = "https://openreview.net/pdf?id=example"
    landing = {"is_oa": True, "landing_page_url": "https://www.nature.com/landing"}
    replies.extend([reply(200, {"title": "Paper", "locations": [landing]}),
                    reply(200, {"openAccessPdf": {"url": url + "#page=2"}}), reply(200, PDF, "application/pdf")])
    result = run("papers", "pdf", "doi:10.1234/test", "-o", "work.pdf")
    assert result.exit_code == 0 and (tmp_path / "work.pdf").read_bytes() == PDF
    assert calls == [(GATEWAY + "/gw/research", {"op": "openalex", "id": "doi:10.1234/test"}),
                     (GATEWAY + "/gw/research", {"op": "s2", "id": "doi:10.1234/test"}),
                     (GATEWAY + "/gw/pdf", {"url": url})]


def test_pdf_only_uses_anonymous_open_candidates(gateway, tmp_path):
    calls, replies = gateway
    url = "https://arxiv.org/pdf/1706.03762"
    replies.extend([reply(200, {"locations": [
        {"is_oa": False, "pdf_url": "https://www.nature.com/closed.pdf"},
        {"is_oa": True, "landing_page_url": "https://www.nature.com/landing"},
        {"is_oa": True, "pdf_url": "https://www.academia.edu/social.pdf"},
        {"is_oa": True, "pdf_url": "https://user:pw@arxiv.org/userinfo.pdf"},
        {"is_oa": True, "pdf_url": "https://unsupported.example/unknown.pdf"},
        {"is_oa": True, "pdf_url": url, "source": {"type": "repository"}},
    ]}), reply(400, {}), reply(200, PDF, "application/pdf")])
    result = run("papers", "pdf", "pmid:123", "-o", "work.pdf")
    assert result.exit_code == 0 and (tmp_path / "work.pdf").read_bytes() == PDF
    assert calls[1:] == [(GATEWAY + "/gw/pdf", {"url": "https://unsupported.example/unknown.pdf"}),
                         (GATEWAY + "/gw/pdf", {"url": url})]


@pytest.mark.parametrize("response", [reply(200, PDF[:-5], "application/pdf"),
                                      reply(200, b"<html>", "application/pdf"), reply(200, PDF, "text/html"),
                                      reply(503, {}), requests.Timeout("sensitive")])
def test_invalid_download_keeps_destination(gateway, tmp_path, response):
    calls, replies = gateway
    target = tmp_path / "work.pdf"
    target.write_bytes(b"original")
    replies.append(response)
    result = run("papers", "pdf", "1706.03762", "-o", str(target))
    assert result.exit_code != 0 and isinstance(result.exception, SystemExit)
    assert target.read_bytes() == b"original" and len(calls) == 1


def test_direct_mode_preserves_index_paths_and_no_implicit_pdf_download(gateway, tmp_path, monkeypatch):
    (tmp_path / ".fcrawlrc").write_text("{}")
    urls = []

    def direct(url, **kwargs):
        urls.append(url)
        return reply(200, {"success": True, "paper": {"title": "Paper"}})

    monkeypatch.setattr(requests, "get", direct)
    result = run("papers", "show", "doi:10.1234/test")
    assert result.exit_code == 0 and "Paper" in result.stdout
    assert urls == ["https://api.firecrawl.dev/v2/search/research/papers/doi:10.1234%2Ftest"]
    result = run("papers", "pdf", "1706.03762", "-o", "work.pdf")
    assert result.exit_code != 0 and "require a gateway" in result.output
    assert not (tmp_path / "work.pdf").exists() and not gateway[0]

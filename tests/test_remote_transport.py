import pytest
import requests
from click.testing import CliRunner
from fcrawl import cli
from fcrawl.utils import remote


def reply(status, body):
    r = requests.Response()
    r.status_code = status
    r.headers["Retry-After"] = "1"
    r._content = body
    return r


@pytest.mark.parametrize("code,payload,retry", [
    (429, b'{"code":"token_busy"}', True), (429, b'{"code":"personal_quota"}', False),
    (503, b'{"code":"pool_busy"}', False), (503, b'{"code":"pool_busy","details":{"dispatched":false}}', True),
    (429, b'unknown', False), (502, b'{"code":"token_busy"}', False),
])
def test_replay_only_before_dispatch(monkeypatch, code, payload, retry):
    responses = iter([reply(code, payload), reply(200, b'{}')])
    monkeypatch.setattr(requests, 'post', lambda *a, **kw: next(responses))
    monkeypatch.setattr(remote.time, 'sleep', lambda delay: None)
    result = remote.post_checked('https://fcrawl.arthurlin.dev/gw/search', json={}, headers={}, timeout=1)
    assert result.status_code == (200 if retry else code)


def test_replay_bound_and_no_redirect(monkeypatch):
    responses = iter([reply(429, b'{"code":"token_busy"}') for _ in range(3)] + [reply(307, b'')])
    def post(url, **kw):
        assert kw['allow_redirects'] is False
        return next(responses)
    monkeypatch.setattr(requests, 'post', post)
    monkeypatch.setattr(remote.time, 'sleep', lambda delay: None)
    def call():
        return remote.post_checked('https://fcrawl.arthurlin.dev/gw/research', json={}, headers={}, timeout=1)
    assert call().status_code == 429
    with pytest.raises(requests.RequestException):
        call()


def test_local_file_cannot_shadow_home_gateway(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    (home / '.fcrawlrc').write_text('{"gateway_token":"home","api_url":"https://fcrawl.arthurlin.dev"}')
    (tmp_path / '.fcrawlrc').write_text('{}')
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.chdir(tmp_path)
    assert remote.load_config()['gateway_token'] == 'home'


def test_no_pdf_miss_on_auth_failure(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('FCRAWL_GATEWAY_TOKEN', 'test')
    monkeypatch.setenv('FIRECRAWL_API_URL', 'https://fcrawl.arthurlin.dev')
    monkeypatch.setattr(requests, 'post', lambda *a, **kw: reply(401, b'{}'))
    result = CliRunner().invoke(cli, ['papers', 'pdf', 'doi:10.1000/xyz123', '--no-scholar'])
    assert result.exit_code and 'authorization' in result.output


def test_gateway_rejects_local_x_provider(monkeypatch):
    monkeypatch.setenv("FCRAWL_GATEWAY_TOKEN", "testing")
    monkeypatch.setenv("FIRECRAWL_API_URL", "https://fcrawl.arthurlin.dev")
    out = CliRunner().invoke(cli, ['x', 'search', 'example', '--provider', 'twscrape'])
    assert out.exit_code and 'requires --provider gateway' in out.output

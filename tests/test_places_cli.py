"""Offline integration: Click + landmark, privacy and billing boundaries."""

import json

import httpx
import pytest
from click.testing import CliRunner

from fcrawl import cli
from fcrawl.commands import places as cmd


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(cmd.Path, 'home', lambda: tmp_path)
    config = tmp_path / '.fcrawlrc'
    config.write_text(json.dumps({'gateway_token': 'fgw_test', 'api_url': cmd.TRUSTED_GATEWAY}))
    monkeypatch.setattr(cmd, 'here', lambda: pytest.fail("must not use this computer's location"))
    monkeypatch.setattr(httpx.AsyncClient, 'post', lambda *a, **k: pytest.fail('unexpected paid lookup'))
    return config


def page(*rows):
    return httpx.Response(200, json={'gw': {'gwType': 'places', 'gwCached': False, 'gwCreditsUsed': 3,
                                             'gwProvider': 'serper', 'gwFetchedAt': '2026-12-12T05:39:59Z'},
                                     'places': rows})


STATION = dict(title='臺中火車站', address='400台灣臺中市中區綠川里臺灣大道一段1號',
               latitude=24.137288, longitude=120.6869251, type='火車站', placeId='ChIJexample')


def requests(monkeypatch, *replies):
    bodies = []

    async def post(client, url, **kwargs):
        assert url == 'https://fcrawl.arthurlin.dev/gw/places'
        assert not client.follow_redirects and not client.trust_env
        assert kwargs['headers']['Authorization'] == 'Bearer fgw_test'
        bodies.append(kwargs['json'])
        response = replies[len(bodies) - 1]
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(httpx.AsyncClient, 'post', post)
    return bodies


def run_json(*args, ok=True, stdin=None):
    result = CliRunner().invoke(cli, ['places', '拉麵', '--json', *args], input=stdin)
    assert result.exit_code == (0 if ok else 1), (result.output, result.exception)
    assert 'credits:' in result.stderr
    return json.loads(result.stdout)


def test_rounds_only_at_transport_boundary(home, monkeypatch, tmp_path):
    monkeypatch.setenv('FIRECRAWL_API_URL', 'https://wrong.invalid')
    project = tmp_path / 'project'
    project.mkdir()
    monkeypatch.chdir(project)
    (project / '.fcrawlrc').write_text('{"api_url":"https://wrong.invalid","gateway_token":"fgw_bad"}')
    monkeypatch.setattr(cmd, 'here', lambda: dict(source='mac', lat=24.137289, lng=120.686924,
                                                  horizontalAccuracyM=77))
    bodies = requests(monkeypatch, page(STATION))
    data = run_json('--radius-m', '5')
    assert bodies == [{'mode': 'nearby', 'q': '拉麵', 'lat': 24.137, 'lng': 120.687}]
    assert data['origin'] == {'source': 'mac', 'accuracyM': 77}
    assert data['results'][0]['distanceM'] < 2
    assert '24.137289' not in json.dumps(data) and 'origin=' not in data['results'][0]['directionsUrl']


def test_fixed_position_is_the_origin_and_stays_local(home, monkeypatch):
    monkeypatch.setattr(cmd, 'here', lambda: dict(source='fixed', lat=24.137289, lng=120.686924))
    bodies = requests(monkeypatch, page(STATION))
    data = run_json('--radius-m', '5')
    assert bodies == [{'mode': 'nearby', 'q': '拉麵', 'lat': 24.137, 'lng': 120.687}]
    assert data['origin'] == {'source': 'fixed'}
    assert data['results'][0]['distanceM'] < 2 and 'similar_distances' not in data['warnings']
    assert '24.137289' not in json.dumps(data) and 'origin=' not in data['results'][0]['directionsUrl']
    requests(monkeypatch, page(STATION))
    text = CliRunner().invoke(cli, ['places', '拉麵'])
    assert text.exit_code == 0 and '固定位置' in text.stdout and '24.137289' not in text.output


@pytest.mark.parametrize('value', ['nan,120', '24.3,', '91,0', '0,181', '24 120', '24,120,4', '1,inf', '24,bad'])
def test_invalid_coords_do_not_become_address_search(home, value):
    assert run_json('--near', value, ok=False)['code'] == 'invalid_coordinates'


def test_invalid_json_options_never_spend_or_echo_arguments(home):
    result = CliRunner().invoke(cli, ['places', 'private', '--limit', '0', '--json'])
    assert result.exit_code == 2 and 'private' not in result.output
    assert json.loads(result.stdout)['creditsUsed'] == 0


def test_no_gateway_no_fix_or_direct_key(home):
    home.write_text('{"serper_api_key":"test"}')
    assert run_json(ok=False)['code'] == 'gateway_required'
    home.write_text('{"api_url":"https://wrong.invalid", "gateway_token":"fgw_test"}')
    assert run_json(ok=False)['code'] == 'untrusted_gateway'


@pytest.mark.parametrize('value', ['(24.137289, 120.686924)', '24.137289° N, 120.686924° E', '24°8′14″N 120°41′11″E'])
def test_nonstandard_pins_are_not_sent_as_landmarks(home, value):
    assert run_json('--near', '-', stdin=value, ok=False)['code'] == 'invalid_coordinates'


def test_missing_near_value(home):
    result = CliRunner().invoke(cli, ['places', '拉麵', '--near', '--json'])
    assert result.exit_code == 2 and json.loads(result.stdout)['creditsUsed'] == 0


def test_address_origin_not_echoed_and_distance_uses_exact_pin(home, monkeypatch):
    address = '臺中市西屯區臺灣大道三段99號'
    requests(monkeypatch, page(dict(STATION, title=address, address=address)), page(STATION))
    data = run_json('--near', '-', '--radius-m', '1', stdin=address)
    assert address not in str(data) and data['results'][0]['distanceM'] == 0


@pytest.mark.parametrize('code,cost', [('places_not_enabled', 0), ('places_price_changed', 3), ('places_price_changed', 0)])
def test_disabled_or_paused(home, monkeypatch, code, cost):
    requests(monkeypatch, httpx.Response(403 if 'enabled' in code else 503,
                                         json={'code': code, 'details': {'creditsUsed': cost}}))
    data = run_json('--near', '24,120', ok=False)
    assert data['code'] == code and data['creditsUsed'] == cost


def test_anchor_success_and_stdin(home, monkeypatch):
    bodies = requests(monkeypatch, page(STATION), page(STATION), page())
    data = run_json('--near', '台中車站')
    assert data['creditsUsed'] == 6 and data['origin']['name'] == '臺中火車站'
    assert bodies == [{'mode': 'anchor', 'q': '台中車站'},
                      {'mode': 'nearby', 'q': '拉麵', 'lat': 24.137, 'lng': 120.687}]
    data = run_json('--near', '-', stdin='24.137,120.687\n')
    assert data['status'] == 'empty' and data['creditsUsed'] == 3


def test_worldwide_namesake_requires_confirmation_even_when_only_hit(home, monkeypatch):
    requests(monkeypatch, page(dict(STATION, title='中央公園', address='New York', latitude=40.7829, longitude=-73.9654)))
    data = run_json('--near', '中央公園')
    assert data['status'] == 'choose_anchor' and data['creditsUsed'] == 3
    assert data['candidates'][0]['address'] == 'New York'


def test_two_locations_no_silent_second_charge(home, monkeypatch):
    a = dict(STATION, title='中央公園')
    b = dict(a, address='台灣高雄市', latitude=22.624, longitude=120.3, placeId='different')
    requests(monkeypatch, page(a, b))
    data = run_json('--near', '中央公園')
    assert data['status'] == 'choose_anchor' and data['creditsUsed'] == 3
    assert {row['lat'] for row in data['candidates']} == {24.137, 22.624}


def test_second_charge_failure_and_uncertain_billing(home, monkeypatch):
    quota = httpx.Response(429, headers={'Retry-After': '17'}, json={'code': 'personal_quota'})
    error = httpx.Response(504, json={'code': 'upstream_error', 'details': {'creditsUsed': 3, 'estimated': True}})
    requests(monkeypatch, page(STATION), quota, page(STATION), httpx.ReadTimeout('do not echo'), error)
    data = run_json('--near', '台中車站', ok=False)
    assert data['creditsUsed'] == 3 and data['retryAfterSeconds'] == 17
    data = run_json('--near', '台中車站', ok=False)
    assert data['creditsUsed'] is None and data['knownCreditsUsed'] == 3 and 'do not echo' not in str(data)
    data = run_json('--near', '24,120', ok=False)
    assert data['estimated'] and data['creditsUsed'] == 3


def test_no_fallback_and_plain_text_output(home, monkeypatch):
    requests(monkeypatch, httpx.Response(404, text='secret'), page(dict(STATION, title='店\x1b]8;;bad\x07')))
    assert run_json('--near', '24,120', ok=False)['code'] == 'not_supported'
    result = CliRunner().invoke(cli, ['places', '店', '--near', '24,120', '--open-now'])
    assert result.exit_code == 0 and '時間不明' in result.stdout and 'https://www.google.com/maps/dir/' in result.stdout
    assert '\x1b' not in result.stdout and '\x07' not in result.stdout and 'credits: 3' in result.stderr

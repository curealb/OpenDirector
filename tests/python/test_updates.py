import asyncio
from copy import deepcopy
import json
from pathlib import Path

import httpx
import pytest

from opendirector import updates


pytestmark = pytest.mark.cpu
RELEASES = json.loads((Path(__file__).parents[2] / 'apps/desktop/tests/releases.json').read_text())


@pytest.fixture
def feed(monkeypatch):
    responses, requests = [], []

    async def send(request):
        requests.append(request)
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    client = httpx.AsyncClient
    monkeypatch.setattr(updates.httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(send), **kw))
    monkeypatch.setattr(updates, '_installation', lambda desktop: ('0.1.5', 'desktop' if desktop else 'source'))
    monkeypatch.setattr(updates, '_platform', lambda: 'macOS arm64')
    return responses, requests


def test_staggered_installers_and_shared_requests(tmp_path, feed, monkeypatch):
    async def run():
        mac = updates.Updates(tmp_path, desktop=True)
        first, second = await asyncio.gather(mac.check(automatic=True), mac.check())
        assert first == second and not first['checking']
        assert (first['latest'], first['compatible'], first['notes']) == ('0.1.8', '0.1.7', 'old')
        assert first['downloadUrl'] == old['assets'][0]['browser_download_url']
        assert first['releaseUrl'] == new['html_url']
        assert (await mac.skip('0.1.8'))['badge']
        assert not (await mac.skip('0.1.7'))['badge']
        await mac.set_automatic(False)
        mac = updates.Updates(tmp_path, desktop=True)
        assert not (await mac.check(automatic=True))['badge']
        assert len(requests) == 2
        assert 'cookie' not in requests[1].headers
        for index, req in enumerate(requests):
            assert str(req.url) == f'{updates.API}?per_page=100&page={index + 1}'
            assert 'authorization' not in req.headers
        result = await mac.check()
        assert result['badge'] and result['compatible'] == '0.1.8'
        assert requests[2].headers['if-none-match'] == '"one"'
        assert requests[3].headers['if-none-match'] == '"two"'
        assert not result['automatic']
        monkeypatch.setattr(updates, '_installation', lambda desktop: ('0.1.8', 'desktop'))
        upgraded = updates.Updates(tmp_path, desktop=True)
        final = await upgraded.check()
        assert final['status'] == 'current' and not final['badge'] and final['skipped'] is None

    responses, requests = feed
    new, old = deepcopy(RELEASES)
    new['assets'] = new['assets'][2:]
    old['body'] = 'old'
    responses.extend([
        httpx.Response(200, json=[old], headers={'ETag': '"one"', 'Link': '<https://example.org>; rel="next"',
                                                'Set-Cookie': 'test=1'}),
        httpx.Response(200, json=[new], headers={'ETag': '"two"'}),
        httpx.Response(304), httpx.Response(200, json=[RELEASES[0]], headers={'ETag': '"three"'}),
        httpx.Response(304), httpx.Response(304),
    ])
    asyncio.run(run())


def test_non_desktop_uses_stable_release_without_installers(tmp_path, feed):
    releases = [dict(RELEASES[0], tag_name=tag) for tag in ('v01.2.3', 'v0.1.12-desktop-test.2', 'v2.0.0-beta')]
    releases.extend([dict(RELEASES[0], draft=True), dict(RELEASES[0], prerelease=True)])
    for version in ('0.1.9', '0.1.10'):
        releases.append(dict(RELEASES[0], tag_name='v' + version, html_url=f'{updates.RELEASES}/tag/v{version}',
                             assets=[], body=f'## {version}'))
    feed[0].append(httpx.Response(200, json=releases))
    result = asyncio.run(updates.Updates(tmp_path).check())
    assert result['latest'] == result['compatible'] == '0.1.10'
    assert result['status'] == 'available' and result['badge']
    assert result['notes'] == '## 0.1.10' and result['downloadUrl'] is None
    assert result['upgradeMethod'] == 'source'


@pytest.mark.parametrize('target,expected', [('Windows x64', 'available'), ('macOS arm64', 'pending'),
                                              ('Windows arm64', 'pending')])
def test_desktop_only_offers_exact_uploaded_asset(tmp_path, feed, monkeypatch, target, expected):
    monkeypatch.setattr(updates, '_platform', lambda: target)
    latest = deepcopy(RELEASES[0])
    latest['assets'][0]['browser_download_url'] += '?redirect=bad'
    feed[0].append(httpx.Response(200, json=[latest]))
    result = asyncio.run(updates.Updates(tmp_path, desktop=True).check())
    assert result['status'] == expected
    assert result['downloadUrl'] == (latest['assets'][2]['browser_download_url'] if expected == 'available' else None)


@pytest.mark.parametrize('response,error', [
    (httpx.Response(200, json=[dict(RELEASES[0], html_url='https://example.org')]), 'invalid'),
    (httpx.Response(200, json=[]), 'invalid'), (httpx.Response(200, content=b'bad'), 'invalid'),
    (httpx.ConnectError('offline'), 'network'), (httpx.ReadTimeout('wait'), 'timeout'),
    (httpx.Response(503), 'server'), (httpx.Response(403), 'limited'), (httpx.Response(429), 'limited'),
])
def test_retry_window_survives_restart(tmp_path, feed, monkeypatch, response, error):
    now = 100 * updates.HOUR
    monkeypatch.setattr(updates, '_now', lambda: now)
    responses, requests = feed
    responses.extend([response, httpx.Response(200, json=RELEASES)])
    state = asyncio.run(updates.Updates(tmp_path).check())
    assert state['error'] == error and state['lastSuccess'] is None
    restarted = updates.Updates(tmp_path)
    asyncio.run(restarted.check(automatic=True))
    if error == 'limited':
        asyncio.run(restarted.check())
        assert state['retryAt'] == now + 60_000
    assert len(requests) == 1
    now += 60_000
    assert asyncio.run(restarted.check())['lastSuccess'] == now
    now += 24 * updates.HOUR - 1
    asyncio.run(restarted.check(automatic=True))
    assert len(requests) == 2
    responses.append(httpx.Response(503, headers={'retry-after': '120'}))
    now += 1
    failed = asyncio.run(restarted.check(automatic=True))
    assert failed['error'] == 'server' and failed['lastSuccess'] == now - 24 * updates.HOUR
    assert failed['retryAt'] == now + 120_000


def test_corrupt_cache_recovers_without_restoring_automatic_checks(tmp_path, feed):
    responses, requests = feed
    responses.extend([httpx.Response(304), httpx.Response(200, json=RELEASES)])
    asyncio.run(updates.Updates(tmp_path).set_automatic(False))
    (tmp_path / 'update-cache.json').write_text('broken')
    service = updates.Updates(tmp_path)
    assert not service.snapshot()['automatic']
    assert asyncio.run(service.check())['badge']
    assert all('if-none-match' not in r.headers for r in requests)
    (tmp_path / 'update-preferences.json').write_text('broken')
    assert not updates.Updates(tmp_path).snapshot()['automatic']


def test_first_check_and_hourly_schedule(tmp_path, feed, monkeypatch):
    delays = []

    async def sleep(seconds):
        if len(delays) == 2:
            raise asyncio.CancelledError()
        delays.append(seconds)

    monkeypatch.setattr(updates.asyncio, 'sleep', sleep)
    feed[0].append(httpx.Response(200, json=RELEASES))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(updates.Updates(tmp_path).schedule())
    assert delays == [60, 3600] and len(feed[1]) == 1
    dev = updates.Updates(tmp_path / 'dev', development=True)
    assert not asyncio.run(dev.check(automatic=True))['automatic']
    assert len(feed[1]) == 1


@pytest.mark.parametrize('installer,editable,kind,method', [
    ('pip', False, 'pip', 'pip'), ('uv', False, 'uv', 'uv'),
    ('pip', True, 'editable', 'source'), ('custom', False, 'unknown', 'manual'),
])
def test_installation_metadata_and_desktop_precedence(tmp_path, monkeypatch, installer, editable, kind, method):
    class Package:
        version = '0.1.6'

        def read_text(self, name):
            return {'INSTALLER': installer, 'direct_url.json': json.dumps({'dir_info': {'editable': editable}})}[name]

    monkeypatch.delenv('OPENDIRECTOR_DESKTOP_EXECUTABLE', raising=False)
    monkeypatch.setattr(updates, '__file__', str(tmp_path / 'site-packages/opendirector/updates.py'))
    monkeypatch.setattr(updates.metadata, 'distribution', lambda name: Package())
    snapshot = updates.Updates(tmp_path).snapshot()
    assert (snapshot['current'], snapshot['installation'], snapshot['upgradeMethod']) == ('0.1.6', kind, method)
    monkeypatch.setenv('OPENDIRECTOR_DESKTOP_EXECUTABLE', 'OpenDirector')
    assert updates.Updates(tmp_path).snapshot()['installation'] == 'desktop'


def test_checkout_without_metadata(tmp_path, monkeypatch):
    def missing(name):
        raise updates.metadata.PackageNotFoundError(name)

    (tmp_path / 'pyproject.toml').write_text('[project]\nversion = "0.1.4"\n')
    monkeypatch.delenv('OPENDIRECTOR_DESKTOP_EXECUTABLE', raising=False)
    monkeypatch.setattr(updates, '__file__', str(tmp_path / 'packages/core/src/opendirector/updates.py'))
    monkeypatch.setattr(updates.metadata, 'distribution', missing)
    state = updates.Updates(tmp_path).snapshot()
    assert (state['installation'], state['current'], state['upgradeMethod']) == ('source', '0.1.4', 'source')

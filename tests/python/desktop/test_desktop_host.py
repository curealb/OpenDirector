import json
import os
import socket
import stat
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from opendirector_api.desktop import (
    DEFAULT_PORT,
    Initialize,
    bind_local_listener,
    remove_server_discovery,
    resolve_preferred_port,
    write_server_discovery,
)
from opendirector_api.main import create_app
from opendirector.infrastructure.local_projects import LocalProjects


pytestmark = pytest.mark.cpu


def test_desktop_local_api_protects_cross_origin_while_allowing_local_clients(tmp_path):
    with TestClient(create_app(LocalProjects(tmp_path))) as client:
        assert client.get('/api/health').status_code == 403
        assert client.get(
            '/api/health',
            headers={'X-OpenDirector-Request': '1', 'Origin': 'https://evil.example'},
        ).status_code == 403
        headers = {'X-OpenDirector-Request': '1'}
        assert client.get('/api/health', headers=headers).json() == {'status': 'ok'}
        assert client.get('/api/creation/projects', headers=headers).status_code == 200


def test_browser_update_requests_share_desktop_state_without_opening_links(tmp_path):
    calls = []

    async def updates(action, value):
        calls.append((action, value))
        return {"installation": "desktop"}

    headers = {"X-OpenDirector-Request": "1"}
    with TestClient(create_app(LocalProjects(tmp_path), desktop_updates=updates)) as client:
        assert client.get('/api/updates').status_code == 403
        client.headers.update(headers)
        assert client.post('/api/updates/check', headers={'Origin': 'https://example.org'}).status_code == 403
        assert client.post('/api/updates/open', json={'url': 'https://example.org'}).status_code == 404
        assert client.post('/api/updates/automatic', json={'enabled': 'false'}).status_code == 422
        assert client.post('/api/updates/skip', json={'version': 'v1.0.0'}).status_code == 422
        assert client.get('/api/updates').json() == {'installation': 'desktop'}
        assert client.post('/api/updates/check').status_code == 200
        assert client.post('/api/updates/automatic', json={'enabled': False}).status_code == 200
        assert client.post('/api/updates/skip', json={'version': '1.0.0'}).status_code == 200
    assert calls == [('snapshot', None), ('check', None), ('automatic', False), ('skip', '1.0.0')]
    assert not (tmp_path / '.opendirector' / 'updates-web').exists()


def test_standalone_web_preferences_survive_restart_but_dev_is_manual(tmp_path, monkeypatch):
    monkeypatch.delenv('OPENDIRECTOR_DESKTOP_EXECUTABLE', raising=False)
    for development, expected in [('0', True), ('0', False), ('1', False)]:
        monkeypatch.setenv('OPENDIRECTOR_DEVELOPMENT', development)
        with TestClient(create_app(LocalProjects(tmp_path)), headers={'X-OpenDirector-Request': '1'}) as client:
            state = client.get('/api/updates').json()
            assert state['automatic'] is expected
            assert state['canAutomate'] is (development == '0')
            assert state['installation'] != 'desktop'
            assert state['lastSuccess'] is None
            assert not client.post('/api/updates/automatic', json={'enabled': development == '1'}).json()['automatic']


def test_desktop_bind_local_listener_steps_past_busy_ports():
    occupants: list[socket.socket] = []
    try:
        first = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        first.bind(('127.0.0.1', 0))
        first.listen(1)
        occupants.append(first)
        base_port = first.getsockname()[1]

        listener = bind_local_listener(base_port, max_attempts=5)
        try:
            chosen = listener.getsockname()[1]
            assert chosen != base_port
            if base_port <= 65531:
                assert base_port < chosen < base_port + 5
            else:
                assert chosen > 0
        finally:
            listener.close()

        fallback = bind_local_listener(base_port, max_attempts=1)
        try:
            assert fallback.getsockname()[1] != base_port
            assert fallback.getsockname()[1] > 0
        finally:
            fallback.close()
    finally:
        for sock in occupants:
            sock.close()


def test_desktop_resolve_preferred_port_defaults_to_18000(monkeypatch):
    monkeypatch.delenv('OPENDIRECTOR_DESKTOP_PORT', raising=False)
    assert resolve_preferred_port() == DEFAULT_PORT == 18000
    monkeypatch.setenv('OPENDIRECTOR_DESKTOP_PORT', '18123')
    assert resolve_preferred_port() == 18123
    monkeypatch.setenv('OPENDIRECTOR_DESKTOP_PORT', 'not-a-port')
    assert resolve_preferred_port() == 18000


def test_desktop_server_discovery_write_and_owned_cleanup(tmp_path):
    state_dir = tmp_path / '.opendirector'
    path = write_server_discovery(state_dir, url='http://127.0.0.1:18000', port=18000, workspace=tmp_path)
    assert path == state_dir / 'server.json'
    payload = json.loads(path.read_text(encoding='utf-8'))
    assert payload == {
        'version': 1,
        'mode': 'desktop',
        'url': 'http://127.0.0.1:18000',
        'port': 18000,
        'pid': os.getpid(),
        'workspace': str(tmp_path),
    }
    if os.name != 'nt':
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    remove_server_discovery(path, pid=os.getpid() + 99999)
    assert path.exists()
    remove_server_discovery(path, pid=os.getpid())
    assert not path.exists()


def test_desktop_initialize_validates_version_and_port():
    assert Initialize.model_validate({'type': 'initialize', 'version': 1}).port is None
    assert Initialize.model_validate({'type': 'initialize', 'version': 1, 'port': 18000}).port == 18000
    for value in [
        dict(type='initialize', version=2),
        dict(type='initialize', version=1, port=-1),
        dict(type='initialize', version=1, port=70000),
        dict(type='initialize', version=1, token='a' * 64),
    ]:
        with pytest.raises(ValueError):
            Initialize.model_validate(value)


def test_desktop_rejects_bad_parent_handshake_without_starting(tmp_path):
    process = subprocess.run([sys.executable, '-m', 'opendirector_api.desktop'],
        input='{"type":"initialize","version":2}\n',
        capture_output=True, text=True, timeout=20, env={**os.environ, 'OPENDIRECTOR_ROOT': str(tmp_path)})
    assert process.returncode == 1
    assert json.loads(process.stdout)['type'] == 'fatal'
    assert not list(tmp_path.iterdir())


def test_desktop_host_serves_local_web_and_api_with_port_stepping_end_to_end(tmp_path):
    dist = tmp_path / 'dist'
    dist.mkdir()
    (dist / 'index.html').write_text('<!doctype html><title>OpenDirector</title>', encoding='utf-8')
    workspace = tmp_path / 'workspace'
    workspace.mkdir()

    occupant = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    occupant.bind(('127.0.0.1', 0))
    occupant.listen(1)
    busy_port = occupant.getsockname()[1]

    runner = (
        'import opendirector_api.desktop as desktop, opendirector_api.main as api_main, opendirector.installation as inst, pathlib\n'
        f'dist = pathlib.Path({str(dist)!r})\n'
        'inst.web_root = lambda: dist\n'
        'api_main.web_root = lambda: dist\n'
        'desktop.runtime_check = lambda: {"python": "3.12"}\n'
        'desktop.main()\n'
    )
    env = {
        **os.environ,
        'OPENDIRECTOR_ROOT': str(workspace),
        'PYTHONPATH': os.pathsep.join([
            str(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'apps', 'api', 'src'))),
            str(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'packages', 'core', 'src'))),
        ]),
    }
    process = subprocess.Popen(
        [sys.executable, '-c', runner],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(json.dumps({'type': 'initialize', 'version': 1, 'port': busy_port}) + '\n')
        process.stdin.flush()

        starting = json.loads(process.stdout.readline())
        assert starting == {'type': 'starting', 'version': 1}
        ready = json.loads(process.stdout.readline())
        assert ready['type'] == 'ready'
        url = ready['url']
        assert url.startswith('http://127.0.0.1:')
        chosen_port = int(url.rsplit(':', 1)[1])
        assert chosen_port != busy_port

        discovery_file = workspace / '.opendirector' / 'server.json'
        discovery = json.loads(discovery_file.read_text(encoding='utf-8'))
        assert discovery['url'] == url
        assert discovery['port'] == chosen_port
        assert discovery['mode'] == 'desktop'
        assert discovery['pid'] == process.pid

        import urllib.error
        import urllib.request

        with urllib.request.urlopen(url + '/', timeout=5) as web_resp:
            assert web_resp.status == 200
            assert 'OpenDirector' in web_resp.read().decode('utf-8')

        with pytest.raises(urllib.error.HTTPError) as missing_header:
            urllib.request.urlopen(url + '/api/health', timeout=5)
        assert missing_header.value.code == 403

        api_req = urllib.request.Request(url + '/api/health', headers={'X-OpenDirector-Request': '1'})
        with urllib.request.urlopen(api_req, timeout=5) as api_resp:
            assert api_resp.status == 200
            assert json.loads(api_resp.read().decode('utf-8')) == {'status': 'ok'}

        process.stdin.write(json.dumps({'type': 'shutdown', 'requestId': 1}) + '\n')
        process.stdin.flush()
        shutdown = json.loads(process.stdout.readline())
        assert shutdown == {'type': 'shutdown-complete'}
        assert process.wait(timeout=15) == 0
        assert not discovery_file.exists()
    finally:
        occupant.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

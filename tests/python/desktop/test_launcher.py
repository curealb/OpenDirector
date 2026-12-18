"""Verify launcher startup and port diagnostics."""

import io
import json
import pytest
import os
import signal
import socket
import subprocess
import sys
import sysconfig
from pathlib import Path
import time
import urllib.request
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from opendirector.infrastructure.local_inference import LocalInferenceBackend

from opendirector import launcher as launcher_module


pytestmark = pytest.mark.cpu


def launcher():
    return launcher_module


def bound_port():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    return listener, listener.getsockname()[1]


def test_port_in_use_detects_a_bound_socket_and_its_release():
    module = launcher()
    listener, port = bound_port()
    try:
        assert module.port_in_use(port) is True
    finally:
        listener.close()
    assert module.port_in_use(port) is False


def test_bound_port_names_the_switch_and_a_free_alternative():
    module = launcher()
    listener, port = bound_port()
    try:
        try:
            module.require_free_port(port, "--port")
        except RuntimeError as error:
            message = str(error)
        else:
            raise AssertionError("a bound port must fail before spawning anything")
    finally:
        listener.close()
    assert f"端口 {port} 已被占用" in message
    assert "--port" in message
    assert str(module.suggested_port(port)) in message


def test_free_port_passes_without_raising():
    module = launcher()
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    free = probe.getsockname()[1]
    probe.close()
    module.require_free_port(free, "--port")


@pytest.mark.parametrize(('encoding', 'hint'), [('cp1252', 'Ctrl+C to stop'), ('utf-8', 'Ctrl+C 退出')])
def test_serve_keeps_running_after_reporting_ready(tmp_path, monkeypatch, encoding, hint):
    module = launcher()
    (tmp_path / 'index.html').touch()
    process = Mock()
    process.poll.return_value = None
    healthy = MagicMock()
    healthy.__enter__.return_value = SimpleNamespace(status=200)
    opener = SimpleNamespace(open=Mock(return_value=healthy))
    wait = Mock(side_effect=KeyboardInterrupt)
    output = io.BytesIO()
    with io.TextIOWrapper(output, encoding=encoding) as stdout:
        monkeypatch.setattr(sys, 'stdout', stdout)
        monkeypatch.setattr(module, 'web_root', lambda: tmp_path)
        monkeypatch.setattr(module, 'data_root', lambda: tmp_path)
        monkeypatch.setattr(module, 'require_free_port', lambda *_: None)
        monkeypatch.setattr(module.subprocess, 'Popen', Mock(return_value=process))
        monkeypatch.setattr(module.urllib.request, 'build_opener', lambda *_: opener)
        monkeypatch.setattr(module.time, 'sleep', wait)

        assert module.start() == 0
        assert f'OpenDirector: http://127.0.0.1:8000  ({hint})' in output.getvalue().decode(encoding)
        wait.assert_called_once()
        process.terminate.assert_called_once()


def test_api_starts_with_parent_pipe_open(tmp_path):
    env = {**os.environ, 'OPENDIRECTOR_ROOT': str(tmp_path),
           'OPENDIRECTOR_LOCAL_MODELS_ROOT': str(tmp_path / 'inference'),
           'OPENDIRECTOR_LOCAL_H3_ROOT': str(tmp_path / 'h3')}
    process = subprocess.Popen(
        [sys.executable, '-m', 'opendirector_api.server', '--port', '0', '--parent-control'],
        env=env, stdin=subprocess.PIPE,
    )
    try:
        discovery = tmp_path / '.opendirector' / 'server.json'
        deadline = time.monotonic() + 30
        while not discovery.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        assert discovery.is_file(), 'API must become ready while the parent pipe is open'
        url = json.loads(discovery.read_text(encoding='utf-8'))['url']
        request = urllib.request.Request(url + '/api/health', headers={'X-OpenDirector-Request': '1'})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as response:
            assert response.status == 200
        process.stdin.close()
        assert process.wait(timeout=25) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdin.close()


@pytest.mark.skipif(os.name != 'nt', reason='Windows console entry point')
def test_windows_serve_command(tmp_path):
    listener, port = bound_port()
    listener.close()
    url = f'http://127.0.0.1:{port}'
    cli = Path(sysconfig.get_path('scripts')) / 'opendirector.exe'
    env = {**os.environ, 'OPENDIRECTOR_ROOT': str(tmp_path / 'data'),
           'OPENDIRECTOR_LOCAL_MODELS_ROOT': str(tmp_path / 'inference'),
           'OPENDIRECTOR_LOCAL_H3_ROOT': str(tmp_path / 'h3')}
    log = tmp_path / 'serve.log'
    with log.open('wb') as output:
        process = subprocess.Popen([cli, 'serve', '--port', str(port)], env=env,
                                   stdout=output, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and process.poll() is None:
            if f'OpenDirector: {url}'.encode() in log.read_bytes():
                break
            time.sleep(.1)
        else:
            pytest.fail(log.read_bytes().decode(errors='replace') or 'CLI did not report readiness')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for path in ('/api/health', '/'):
            request = urllib.request.Request(url + path, headers={'X-OpenDirector-Request': '1'})
            with opener.open(request, timeout=5) as response:
                assert response.status == 200
    finally:
        if process.poll() is None:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], check=True)
        process.wait(timeout=10)


@pytest.mark.skipif(os.name != 'posix', reason='POSIX CLI lifecycle and signal propagation')
@pytest.mark.parametrize('stop_signal', [signal.SIGINT, signal.SIGTERM, signal.SIGKILL] if os.name == 'posix' else [])
def test_cli_exit_and_abrupt_parent_death_release_api_port_and_runtime_lock(tmp_path, stop_signal):
    listener, port = bound_port()
    listener.close()
    runtime = tmp_path / 'inference'
    env = {**os.environ, 'OPENDIRECTOR_ROOT': str(tmp_path / 'data'),
           'OPENDIRECTOR_LOCAL_MODELS_ROOT': str(runtime),
           'OPENDIRECTOR_LOCAL_H3_ROOT': str(tmp_path / 'h3')}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    api_pid = None
    sentinel = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(60)'], start_new_session=True)
    with (tmp_path / 'cli.log').open('w+') as log:
        process = subprocess.Popen([sys.executable, '-m', 'opendirector.cli', 'serve', '--port', str(port)],
                                   env=env, stdout=log, stderr=log, start_new_session=True)
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                assert process.poll() is None
                try:
                    request = urllib.request.Request(f'http://127.0.0.1:{port}/api/health', headers={'X-OpenDirector-Request': '1'})
                    with opener.open(request, timeout=.5) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(.05)
            else:
                raise AssertionError('CLI did not become ready')
            discovery = tmp_path / 'data' / '.opendirector' / 'server.json'
            server = json.loads(discovery.read_text())
            assert server['port'] == port
            child = server['pid']
            parent = subprocess.check_output(['ps', '-o', 'ppid=', '-p', str(child)], text=True)
            assert int(parent) == process.pid
            api_pid = child
            os.kill(process.pid, stop_signal)
            if stop_signal == signal.SIGINT:
                time.sleep(.05)
                try:
                    os.kill(process.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
            assert process.wait(timeout=15) == (-signal.SIGKILL if stop_signal == signal.SIGKILL else 0)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                observed = subprocess.run(['ps', '-o', 'stat=', '-p', str(api_pid)], capture_output=True, text=True).stdout.strip()
                if not observed or observed.startswith('Z'):
                    break
                time.sleep(.05)
            assert not observed or observed.startswith('Z'), observed
            assert not launcher_module.port_in_use(port)
            assert not discovery.exists()
            backend = LocalInferenceBackend(tmp_path)
            backend.root = runtime
            backend.state_file = runtime / 'local-models.json'
            backend.open()
            backend.lock.release()
            assert sentinel.poll() is None
        except BaseException:
            log.seek(0)
            print(log.read())
            raise
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            if api_pid:
                try:
                    os.kill(api_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            sentinel.terminate()
            sentinel.wait()

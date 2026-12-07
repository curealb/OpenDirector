"""Verify launcher startup and port diagnostics."""

import io
import pytest
import socket
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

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

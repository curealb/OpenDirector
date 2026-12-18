import asyncio
import json
import os
import sys
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from opendirector.agent import catalog, cli_discovery, native
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api.main import create_app
from process_helpers import python_cli

pytestmark = pytest.mark.cpu


@pytest.fixture(autouse=True)
def isolated_xdg(tmp_path, monkeypatch):
    for name in ('XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CONFIG_HOME'):
        monkeypatch.setenv(name, str(tmp_path / name))


def test_command_pins_permission_policy_and_turn_skills(tmp_path, monkeypatch):
    monkeypatch.setattr(native, 'executable', lambda _: 'codebuddy')
    work = tmp_path / 'work'
    work.mkdir()
    args, _ = native.command('workbuddy', work, 'socket', 'token', 'hy4-preview', '', [])
    assert args[0] == 'codebuddy'
    shell = 'PowerShell' if os.name == 'nt' else 'Bash'
    for flag, value in (('--output-format', 'stream-json'), ('--permission-mode', 'dontAsk'),
                        ('--setting-sources', ''), ('--model', 'hy4-preview'),
                        ('--tools', f'Skill,{shell},Read,ViewImage')):
        assert args[args.index(flag) + 1] == value
    allowed = args[args.index('--allowedTools') + 1:args.index('--permission-mode')]
    assert allowed == ['Skill(opendirector:*)', shell, 'Read', 'ViewImage']
    assert args[args.index('--input-format') + 1] == 'stream-json'
    assert '--replay-user-messages' in args
    assert '--strict-mcp-config' in args
    plugin = work / 'plugin'
    assert json.loads((plugin / '.claude-plugin/plugin.json').read_text())['name'] == 'opendirector'
    assert (plugin / 'skills').exists()


def test_auth_failure_maps_to_login_error_code():
    with pytest.raises(ProjectError) as error:
        native.text_events('workbuddy', {'type': 'assistant', 'error': 'authentication_failed'})
    assert error.value.code == 'agent_cli_login'
    assert '/login' in str(error.value)


def test_stream_events_translate_like_claude_protocol():
    raw = {'type': 'assistant', 'session_id': 's1',
           'message': {'content': [{'type': 'text', 'text': '你好'}]}}
    assert native.event_like('workbuddy', raw)
    assert native.text_events('workbuddy', raw) == [{'type': 'delta', 'text': '你好'}]
    assert not native.event_like('workbuddy', {'type': 'assistant', 'message': {'content': ['x']}})
    assert not native.event_like('workbuddy', {'type': 'unknown'})
    assert native.reported_model('workbuddy', {'type': 'system', 'subtype': 'init', 'model': 'hy4-preview'}) == 'hy4-preview'


def test_discovery_prefers_path_then_windows_desktop_bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_discovery.shutil, 'which', lambda _: None)
    monkeypatch.setattr(cli_discovery.sys, 'platform', 'win32')
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    bundled = tmp_path / 'Programs/WorkBuddy AI/resources/app.asar.unpacked/cli/bin/codebuddy.exe'
    bundled.parent.mkdir(parents=True)
    bundled.touch()
    bundled.chmod(0o755)
    assert cli_discovery.cli_executable('codebuddy') == str(bundled)
    monkeypatch.setattr(cli_discovery.shutil, 'which', lambda name: '/usr/bin/' + name)
    assert cli_discovery.cli_executable('codebuddy') == '/usr/bin/codebuddy'


@pytest.mark.skipif(os.name == 'nt', reason='POSIX desktop bundle layout')
def test_discovery_macos_desktop_bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_discovery.shutil, 'which', lambda _: None)
    monkeypatch.setattr(cli_discovery.sys, 'platform', 'darwin')
    monkeypatch.setattr(cli_discovery.Path, 'home', lambda: tmp_path)
    bundled = tmp_path / 'Applications/WorkBuddy AI.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy'
    bundled.parent.mkdir(parents=True)
    bundled.touch()
    bundled.chmod(0o755)
    assert cli_discovery.cli_executable('codebuddy') == str(bundled)


def test_model_catalog_uses_control_response(tmp_path, monkeypatch):
    cli = python_cli(tmp_path / 'codebuddy', '''import json, sys
request = json.loads(sys.stdin.readline())
assert request['type'] == 'control_request'
print(json.dumps({'type': 'control_response', 'response': {'subtype': 'success',
    'request_id': request['request_id'], 'response': {'models': [
        {'id': 'hy4flash-free', 'name': 'Hy4 flash'},
        {'id': 'hy4flash', 'name': 'Hy4 flash'},
        {'id': 'hy4std', 'name': 'Hy4'}]}}}), flush=True)
sys.stdin.read()
''')
    monkeypatch.setattr(catalog, 'executable', lambda _: str(cli))
    rows = asyncio.run(catalog.model_choices('workbuddy'))
    assert [row['id'] for row in rows] == ['hy4flash-free', 'hy4flash', 'hy4std']
    assert rows[0]['label'] == 'Hy4 flash (hy4flash-free)'
    assert rows[1]['label'] == 'Hy4 flash (hy4flash)'
    assert rows[2]['label'] == 'Hy4'
    assert rows[0]['efforts'] == []


def test_model_catalog_tolerates_slow_workbuddy_initialize(tmp_path, monkeypatch):
    cli = python_cli(tmp_path / 'slow-codebuddy', '''import json, sys, time
time.sleep(16)
request = json.loads(sys.stdin.readline())
print(json.dumps({'type': 'control_response', 'response': {'subtype': 'success',
    'request_id': request['request_id'], 'response': {'models': [
        {'id': 'hy4flash-free', 'name': 'Hy4 flash'}]}}}), flush=True)
sys.stdin.read()
''')
    monkeypatch.setattr(catalog, 'executable', lambda _: str(cli))
    rows = asyncio.run(catalog.model_choices('workbuddy'))
    assert rows == [{'id': 'hy4flash-free', 'label': 'Hy4 flash', 'efforts': []}]


def test_silent_zero_exit_reports_output_invalid(tmp_path, monkeypatch):
    local = LocalProjects(tmp_path)
    script = tmp_path / 'silent_cli.py'
    script.write_text('import sys\nsys.stdin.read()\n', encoding='utf-8')
    monkeypatch.setattr(native, 'executable', lambda _: sys.executable)
    monkeypatch.setattr(native, 'command', lambda kind, work, socket, token, model, model_url, catalog, **kwargs: (
        [sys.executable, str(script)], {**os.environ, **(kwargs.get('bridge_env') or {})}))
    with TestClient(create_app(local), headers={'X-OpenDirector-Request': '1',
            'X-OpenDirector-Session': str(uuid4())}) as client:
        pid = str(uuid4())
        path = f'/api/creation/projects/{pid}'
        assert client.post(path + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': 'Silent CLI'}}).status_code == 200
        assert client.post(path + '/open').status_code == 200
        response = client.post(path + '/assistant/turns', json={'id': str(uuid4()),
            'runtime': 'workbuddy', 'runtimeModel': 'hy4flash-free', 'text': 'Reply OK.'})
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        reply = events[-1]['conversation']['messages'][-1]
        assert reply['errorCode'] == 'agent_cli_output_invalid'


@pytest.mark.skipif(os.name != 'nt', reason='Windows npm shim layout')
def test_windows_cmd_shim_resolves_to_node_entry(tmp_path, monkeypatch):
    shim = tmp_path / 'codebuddy.cmd'
    shim.write_text('@echo off\n', encoding='utf-8')
    entry = tmp_path / 'node_modules/@tencent-ai/codebuddy-code/bin/codebuddy'
    entry.parent.mkdir(parents=True)
    entry.write_text('// entry\n', encoding='utf-8')
    monkeypatch.setattr(native, 'executable', lambda _: str(shim))
    monkeypatch.setattr(native.shutil, 'which', lambda name: 'C:\\nodejs\\node.exe' if name == 'node' else None)
    work = tmp_path / 'work'
    work.mkdir()
    args, _ = native.command('workbuddy', work, 'sock', 'tok', None, '', [])
    assert args[0] == 'C:\\nodejs\\node.exe'
    assert args[1] == str(entry)
    assert args[2] == '-p'


def test_cleanup_failure_does_not_mask_primary_turn_error(tmp_path, monkeypatch):
    local = LocalProjects(tmp_path)
    script = tmp_path / 'failing_cli.py'
    script.write_text('import sys\nsys.stdin.read()\nprint("provider rejected the model")\nraise SystemExit(1)\n',
                      encoding='utf-8')
    monkeypatch.setattr(native, 'executable', lambda _: sys.executable)
    monkeypatch.setattr(native, 'command', lambda kind, work, socket, token, model, model_url, catalog, **kwargs: (
        [sys.executable, str(script)], {**os.environ, **(kwargs.get('bridge_env') or {})}))
    async def unconfirmable(process, *, group=False):
        raise native.ProcessCleanupError()
    monkeypatch.setattr(native, 'terminate', unconfirmable)
    with TestClient(create_app(local), headers={'X-OpenDirector-Request': '1',
            'X-OpenDirector-Session': str(uuid4())}) as client:
        pid = str(uuid4())
        path = f'/api/creation/projects/{pid}'
        assert client.post(path + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': 'Cleanup mask'}}).status_code == 200
        assert client.post(path + '/open').status_code == 200
        response = client.post(path + '/assistant/turns', json={'id': str(uuid4()),
            'runtime': 'workbuddy', 'runtimeModel': 'no-such-model', 'text': 'Reply OK.'})
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        reply = events[-1]['conversation']['messages'][-1]
        assert reply['errorCode'] == 'agent_cli_exit'
        assert 'provider rejected the model' in reply['error']


def test_terminate_reaps_an_already_exited_child(tmp_path):
    async def scenario():
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-c', 'pass', stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
        await asyncio.sleep(0.3)
        await native.terminate(process, group=True)
        assert process.returncode is not None
    asyncio.run(scenario())


def test_readiness_detects_login_gate_on_stderr(tmp_path, monkeypatch):
    from opendirector.agent import runtime
    cli = python_cli(tmp_path / 'codebuddy', "import sys\nprint('Authentication required. Please use /login command to sign in to your account', file=sys.stderr)\n")
    monkeypatch.setattr(runtime.native, 'executable', lambda _: str(cli))
    assert asyncio.run(runtime.runtime_readiness('workbuddy')) == 'needs_login'


def test_unconfirmed_cleanup_surfaces_without_primary_failure(tmp_path, monkeypatch):
    local = LocalProjects(tmp_path)
    script = tmp_path / 'cleanup_cli.py'
    script.write_text('import sys, json\nsys.stdin.read()\n'
                      'print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "cleanup check"}]}}))\n',
                      encoding='utf-8')
    monkeypatch.setattr(native, 'executable', lambda _: sys.executable)
    monkeypatch.setattr(native, 'command', lambda kind, work, socket, token, model, model_url, catalog, **kwargs: (
        [sys.executable, str(script)], {**os.environ, **(kwargs.get('bridge_env') or {})}))
    async def unconfirmable(process, *, group=False):
        raise native.ProcessCleanupError()
    monkeypatch.setattr(native, 'terminate', unconfirmable)
    with TestClient(create_app(local), headers={'X-OpenDirector-Request': '1',
            'X-OpenDirector-Session': str(uuid4())}) as client:
        pid = str(uuid4())
        path = f'/api/creation/projects/{pid}'
        assert client.post(path + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': 'Cleanup surface'}}).status_code == 200
        assert client.post(path + '/open').status_code == 200
        response = client.post(path + '/assistant/turns', json={'id': str(uuid4()),
            'runtime': 'workbuddy', 'runtimeModel': 'no-such-model', 'text': 'Reply OK.'})
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        reply = events[-1]['conversation']['messages'][-1]
        assert reply['errorCode'] == 'agent_cli_cleanup_failed'

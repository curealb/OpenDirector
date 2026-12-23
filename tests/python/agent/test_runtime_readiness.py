import asyncio
import codecs
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from capabilities import requires_posix
from opendirector import cli
from opendirector.agent import catalog, runtime, windows_powershell
from opendirector.domain.projects import ProjectError
from process_helpers import assert_process_exited, python_cli
from typer.testing import CliRunner

pytestmark = pytest.mark.cpu


# Runtime readiness

@pytest.mark.parametrize(('engine', 'output', 'exit_code', 'expected'), [
    ('codex', '', 0, 'ready'),
    ('codex', '', 1, 'needs_login'),
    ('claude', '{"loggedIn":true}', 0, 'ready'),
    ('claude', '{"loggedIn":false}', 1, 'needs_login'),
    ('claude', 'invalid output', 0, 'unknown'),
    ('workbuddy', 'Authentication required. Please use /login command to sign in to your account', 0, 'needs_login'),
    ('workbuddy', 'Logged in as user@example.com', 0, 'ready'),
    ('workbuddy', '', 1, 'unknown'),
])
@requires_posix()
def test_login_readiness(tmp_path, monkeypatch, engine, output, exit_code, expected):
    cli = tmp_path / 'cli'
    cli = python_cli(cli, f'print({output!r})\nraise SystemExit({exit_code})\n')
    cli.chmod(0o755)
    monkeypatch.setattr(runtime.native, 'executable', lambda _: cli)
    assert asyncio.run(runtime.runtime_readiness(engine)) == expected


def test_missing_install(monkeypatch):
    monkeypatch.setattr(runtime.native, 'executable', lambda _: None)
    assert asyncio.run(runtime.runtime_readiness('codex')) == 'not_installed'


def test_cold_installation_requests_on_distinct_event_loops(monkeypatch):
    started, peer_finished, release = Event(), Event(), Event()

    def install(_):
        started.set()
        assert release.wait(8)
        return '/installed/codex'

    async def peer():
        task = asyncio.create_task(runtime.installation_cached('codex'))
        await asyncio.sleep(0)
        peer_finished.set()
        return await task

    monkeypatch.setattr(runtime, 'installation', install)
    with ThreadPoolExecutor(max_workers=2) as executor:
        leader = executor.submit(lambda: asyncio.run(runtime.installation_cached('codex')))
        try:
            assert started.wait(5)
            follower = executor.submit(lambda: asyncio.run(peer()))
            assert peer_finished.wait(5)
        finally:
            release.set()
        assert leader.result(timeout=6) == follower.result(timeout=6) == '/installed/codex'


def test_missing_git_is_not_reported_ready():
    for engine in ['default', 'opencode']:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_missing_git_is_not_reported_ready(engine, monkeypatch)


def check_missing_git_is_not_reported_ready(engine, monkeypatch):
    class Process:
        returncode = 0

        async def communicate(self):
            return b'1.19.5\n', b''

        async def wait(self):
            return 0

    async def spawn(*args, **kwargs):
        if args[0] == 'git':
            raise FileNotFoundError('git')
        return Process()

    monkeypatch.setattr(runtime.native, 'bundled_engine', lambda: 'opencode')
    monkeypatch.setattr(runtime.native, 'executable', lambda _: '/bin/opencode')
    monkeypatch.setattr(runtime.native.asyncio, 'create_subprocess_exec', spawn)
    assert asyncio.run(runtime.runtime_readiness(engine)) == 'unknown'


def test_catalog_probes_cli_and_bundled_separately(monkeypatch):
    calls = []

    async def probe(engine):
        calls.append(engine)
        return 'needs_login' if engine == 'claude' else 'ready'

    monkeypatch.setattr(runtime, 'runtime_readiness', probe)
    result = asyncio.run(runtime.configured_runtimes())
    assert calls == ['default', 'opencode', 'jiuwenswarm', 'deepseek', 'codex', 'claude', 'pi', 'antigravity', 'workbuddy']
    assert [item['status'] for item in result] == ['ready', 'ready', 'ready', 'ready', 'ready', 'needs_login', 'ready', 'ready', 'ready']


def test_opencode_binary_sources(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_opencode_binary_sources(monkeypatch, tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_opencode_cli_and_default_use_separate_model_paths(tmp_path, monkeypatch)


def check_opencode_binary_sources(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime.native, 'ROOT', tmp_path)
    monkeypatch.setattr(runtime.native, 'BUNDLED', tmp_path / 'bundled')
    monkeypatch.setattr(runtime.native.shutil, 'which', lambda name: '/local/bin/' + name)
    assert runtime.native.executable('default') is None
    binary = tmp_path / 'node_modules/opencode-ai/bin/opencode.exe'
    binary.parent.mkdir(parents=True)
    binary.touch()
    assert runtime.native.executable('default') == str(binary)
    assert runtime.native.executable('opencode') == '/local/bin/opencode'


def check_opencode_cli_and_default_use_separate_model_paths(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(runtime.native, 'executable', lambda name: '/bin/' + name)
    monkeypatch.setenv('XDG_CONFIG_HOME', '/existing/config')
    cli_args, cli_env = runtime.native.command('opencode', tmp_path, '/tmp/socket', 'turn-token', 'local/my-model', '', [])
    cli_config = json.loads(cli_env['OPENCODE_CONFIG_CONTENT'])
    assert cli_args[0] == '/bin/opencode'
    assert cli_args[-1] == 'local/my-model'
    assert cli_env['XDG_CONFIG_HOME'] == '/existing/config'
    assert 'provider' not in cli_config
    assert 'OPENDIRECTOR_MODEL_KEY' not in cli_env
    args, env = runtime.native.command('default', tmp_path, '/tmp/socket', 'turn-token', 'project-model', 'http://loopback', [])
    config = json.loads(env['OPENCODE_CONFIG_CONTENT'])
    assert args[0] == '/bin/default'
    assert args[-1] == 'opendirector/project-model'
    assert env['XDG_CONFIG_HOME'] == str(tmp_path)
    assert config['provider']['opendirector']['options']['baseURL'] == 'http://loopback'
    assert runtime.runtime_spec('opencode').modelSource == 'cli'
    assert runtime.runtime_spec('default').modelSource == 'settings'


@pytest.mark.parametrize('path_suffix', ['/runtimes/codex/status', '/runtimes'])
def test_assistant_login_expiry_revokes_only_unchanged_verifications(tmp_path, monkeypatch, path_suffix):
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from opendirector_api.main import create_app
    from opendirector.infrastructure.local_projects import LocalProjects
    from opendirector.infrastructure.model_configs import ModelConfigs

    configs = ModelConfigs(tmp_path)
    configs.save_harness_capabilities('codex', ['agent', 'image'])
    for kind in ('agent', 'image'):
        _, revision = configs.harness_for_verification('codex', kind)
        configs.mark_harness_verified('codex', kind, revision, 'original')

    async def probe(engine):
        if engine != 'codex':
            return 'ready'
        _, revision = configs.harness_for_verification('codex', 'image', force=True)
        configs.mark_harness_verified('codex', 'image', revision, 'new')
        return 'needs_login'

    monkeypatch.setattr(runtime, 'runtime_readiness', probe)
    monkeypatch.setattr(runtime, 'installation', lambda _: '/installed/cli')
    pid = str(uuid4())
    path = f'/api/creation/projects/{pid}'
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
        'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}) as client:
        client.post(path + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': 'Login'}}).raise_for_status()
        client.get(path + '/assistant' + path_suffix).raise_for_status()
    remaining, = configs.verified_harness_configs('codex')
    assert remaining['kind'] == 'image' and remaining['verificationFingerprint'] == 'new'


def test_runtime_catalog_can_skip_probes_and_check_one_harness(tmp_path, monkeypatch):
    from uuid import uuid4

    from fastapi.testclient import TestClient
    from opendirector.infrastructure.local_projects import LocalProjects
    from opendirector_api.main import create_app
    calls = []
    async def probe(engine):
        calls.append(engine)
        return 'ready'
    monkeypatch.setattr(runtime, 'runtime_readiness', probe)
    # One seam decides installation for every engine, so a single patch covers them.
    monkeypatch.setattr(runtime, 'installation', lambda _: '/installed/cli')
    pid = str(uuid4())
    path = f'/api/creation/projects/{pid}'
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
        'X-OpenDirector-Request':'1','X-OpenDirector-Session':str(uuid4())}) as client:
        assert client.post(path+'/commands', json={'type':'project.create','projectId':pid,
            'commandId':str(uuid4()),'payload':{'name':'Probes'}}).status_code == 200
        rows = client.get(path+'/assistant/runtimes?probe=false').json()
        assert not calls
        assert next(row for row in rows if row['id']=='opencode')['status']=='ready'
        assert next(row for row in rows if row['id']=='jiuwenswarm')['status']=='checking'
        response = client.get(path+'/assistant/runtimes/codex/status')
        assert response.status_code == 200
        assert response.json()['status']=='ready'
        assert calls == ['codex']


@pytest.mark.parametrize('content, expected', [
    ('echo "postinstall was not run"\nexit 1\n', 'unknown'),
    (f'#!{sys.executable}\nraise SystemExit(1)\n', 'unknown'),
    (f'#!{sys.executable}\nimport sys\nassert sys.argv[1:] == ["--version"]\nprint("1.19.5")\n', 'ready'),
])
@requires_posix()
def test_bundled_readiness_runs_binary(tmp_path, monkeypatch, content, expected):
    binary = tmp_path / 'opencode.exe'
    if content.startswith('#!'):
        binary = python_cli(binary, content)
    else:
        binary.write_text(content)
    binary.chmod(0o755)
    monkeypatch.setattr(runtime.native, 'executable', lambda _: str(binary))
    assert asyncio.run(runtime.runtime_readiness('default')) == expected


def test_skill_endpoint_reports_incomplete_bundled_install(tmp_path, monkeypatch):
    from uuid import uuid4

    from fastapi.testclient import TestClient
    from opendirector.infrastructure.local_projects import LocalProjects
    from opendirector_api.main import create_app

    binary = tmp_path / 'opencode.exe'
    binary.write_text('echo "postinstall was not run"\nexit 1\n')
    binary.chmod(0o755)
    monkeypatch.setattr('opendirector.agent.skills.executable', lambda _: str(binary))
    pid = str(uuid4())
    path = f'/api/creation/projects/{pid}'
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
        'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}) as client:
        assert client.post(path + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': 'Incomplete install'}}).status_code == 200
        response = client.get(path + '/assistant/skills')
        assert response.status_code == 503
        assert response.json()['code'] == 'agent_dependency_unavailable'
        assert 'pip install' in response.json()['detail']
        english = client.get(path + '/assistant/skills', headers={'Accept-Language': 'en-US'})
        assert english.status_code == 503
        assert 'pip install' in english.json()['detail']
        assert 'Bundled Agent' in english.json()['detail']
        assert '磁盘空间' not in response.json()['detail']

def test_jiuwenswarm_readiness_uses_the_executable_installation_resolved(monkeypatch):
    """Only runtime.installation() is mocked: the resolved path must reach the CLI call."""
    from opendirector.agent import jiuwenswarm
    seen = []
    async def query(operation, *, binary=None):
        seen.append((operation, binary))
        return {'models': [{'selection_key': 'local/m', 'display_name': 'm', 'is_default': True}]}
    monkeypatch.setattr(runtime, 'installation', lambda _: '/resolved/jiuwenswarm')
    monkeypatch.setattr(jiuwenswarm, 'query', query)
    def path_lookup():
        raise AssertionError('readiness must not probe PATH again')
    monkeypatch.setattr(jiuwenswarm, 'executable', path_lookup)
    assert asyncio.run(runtime.runtime_readiness('jiuwenswarm')) == 'ready'
    assert seen == [('protocol.capabilities', '/resolved/jiuwenswarm'), ('model.list', '/resolved/jiuwenswarm')]


# Runtime catalog

def test_native_model_catalog(tmp_path_factory):
    for engine in ['codex', 'claude']:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            check_native_model_catalog(tmp_path, monkeypatch, engine)


def check_native_model_catalog(tmp_path, monkeypatch, engine):
    script = tmp_path / 'cli'
    script = python_cli(script, f'''#!{sys.executable}
import json, sys
for line in sys.stdin:
    request = json.loads(line)
    if request.get('method') == 'initialize':
        response = {{'id': request['id'], 'result': {{}}}}
    elif request.get('method') == 'initialized':
        continue
    elif request.get('method') == 'config/read':
        response = {{'id': request['id'], 'result': {{'config': {{}}}}}}
    elif request.get('method') == 'model/list':
        response = {{'id': request['id'], 'result': {{'data': [{{'model':'native-model', 'displayName':'Native Model', 'supportedReasoningEfforts':[{{'reasoningEffort':'high'}}]}}], 'nextCursor':None}}}}
    else:
        assert request['request'] == {{'subtype':'initialize'}}
        response = {{'type':'control_response', 'response':{{'subtype':'success','request_id':request['request_id'],'response':{{'models':[{{'value':'native-model','displayName':'Native Model'}},{{'value':'disabled','disabled':True}}]}}}}}}
    print(json.dumps(response), flush=True)
''')
    script.chmod(0o755)
    monkeypatch.setattr(catalog, 'executable', lambda _: str(script))
    result = asyncio.run(catalog.model_choices(engine))
    assert result == [{'id': 'native-model', 'label': 'Native Model', 'efforts': ['high'] if engine == 'codex' else []}]


def test_uninstalled_catalog(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        check_uninstalled_catalog(monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_opencode_native_catalog(tmp_path, monkeypatch)


def check_uninstalled_catalog(monkeypatch):
    monkeypatch.setattr(catalog, 'executable', lambda _: None)
    with pytest.raises(ProjectError, match='尚未安装'):
        asyncio.run(catalog.model_choices('codex'))


def check_opencode_native_catalog(tmp_path, monkeypatch):
    script = tmp_path / 'opencode'
    script = python_cli(script, f'#!{sys.executable}\nimport sys\nif sys.argv[1:] == ["debug", "config"]: print("{{}}")\nelse: print("local/my-model\\nopencode/free-model")\n')
    script.chmod(0o755)
    monkeypatch.setattr(catalog, 'executable', lambda _: str(script))
    assert asyncio.run(catalog.model_choices('opencode')) == [
        {'id': 'local/my-model', 'label': 'local/my-model', 'efforts': []},
        {'id': 'opencode/free-model', 'label': 'opencode/free-model', 'efforts': []}]


def test_catalog_marks_the_configured_default(tmp_path_factory):
    for engine in ['codex', 'claude']:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            check_catalog_marks_the_configured_default(tmp_path, monkeypatch, engine)


def check_catalog_marks_the_configured_default(tmp_path, monkeypatch, engine):
    script = tmp_path / 'cli'
    script = python_cli(script, f'''#!{sys.executable}
import sys,json
for line in sys.stdin:
    request=json.loads(line)
    if request.get('method') == 'initialize': result={{}}
    elif request.get('method') == 'initialized': continue
    elif request.get('method') == 'config/read': result={{'config':{{'model':'configured-model'}}}}
    elif request.get('method') == 'model/list': result={{'data':[
      {{'model':'built-in','displayName':'Built in','isDefault':True}},
      {{'model':'configured-model','displayName':'Configured'}}]}}
    else:
        print(json.dumps({{'type':'control_response','response':{{'subtype':'success','request_id':request['request_id'],
          'response':{{'models':[{{'value':'default','resolvedModel':'configured-model','displayName':'Default'}}]}}}}}}),flush=True)
        continue
    print(json.dumps({{'id':request['id'],'result':result}}),flush=True)
''')
    script.chmod(0o755)
    monkeypatch.setattr(catalog, 'executable', lambda _: str(script))
    rows = asyncio.run(catalog.model_choices(engine))
    defaults = [item for item in rows if item.get('isDefault')]
    assert len(defaults) == 1
    assert defaults[0]['label'] == ('Configured' if engine == 'codex' else 'configured-model')


def test_opencode_default_prefers_config_over_recent(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_opencode_default_prefers_config_over_recent(tmp_path, monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_codex_default_is_forwarded_to_isolated_launch(tmp_path, monkeypatch)


def check_opencode_default_prefers_config_over_recent(tmp_path, monkeypatch):
    script = tmp_path / 'cli'
    script = python_cli(script, f'''#!{sys.executable}
import sys,json
print(json.dumps({{'model':'local/configured'}}) if sys.argv[1:]==['debug','config'] else 'local/recent\\nlocal/configured')
''')
    script.chmod(0o755)
    monkeypatch.setattr(catalog, 'executable', lambda _: str(script))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    state = tmp_path / 'opencode'
    state.mkdir()
    (state / 'model.json').write_text(json.dumps({'recent':[{'providerID':'local','modelID':'recent'}]}))
    assert [item['id'] for item in asyncio.run(catalog.model_choices('opencode')) if item.get('isDefault')] == ['local/configured']


def check_codex_default_is_forwarded_to_isolated_launch(tmp_path, monkeypatch):
    from uuid import uuid4

    from opendirector.agent.context import RunContext
    from opendirector.agent.runtime import AgentRuntimes
    async def models(engine):
        return [{'id': 'configured-model', 'isDefault': True}]
    monkeypatch.setattr(catalog, 'model_choices', models)
    runtimes = AgentRuntimes(None, None, None)
    seen = []
    async def stream(run, gateway):
        seen.append(run.runtime_model)
        yield {'type': 'delta', 'text': 'ok'}
    runtimes.adapter.stream = stream
    run = RunContext(runtime='codex', project_id=uuid4(), turn_id=uuid4(), session=str(uuid4()),
        directory=tmp_path, config=None, messages=[], selected_skills=[])
    async def consume():
        return [event async for event in runtimes.stream(run)]
    events = asyncio.run(consume())
    assert seen == ['configured-model']
    assert events[0] == {'type': 'model', 'model': 'configured-model'}
    assert run.runtime_model is None


def test_opencode_fallback_uses_native_provider_defaults(tmp_path_factory):
    for configured_providers, expected in [
        ([], 'native/ranked-model'), (['local'], 'local/local-default')]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            check_opencode_fallback_uses_native_provider_defaults(tmp_path, monkeypatch, configured_providers, expected)


def check_opencode_fallback_uses_native_provider_defaults(tmp_path, monkeypatch, configured_providers, expected):
    script = tmp_path / 'cli'
    script = python_cli(script, f'''#!{sys.executable}
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
if sys.argv[1] == 'models':
    print('native/alphabetical-first\\nnative/ranked-model\\nlocal/local-default')
elif sys.argv[1:3] == ['debug', 'config']:
    print(json.dumps({{'provider':dict.fromkeys({configured_providers!r}, {{}})}}))
else:
    assert sys.argv[1:] == ['serve','--pure','--hostname','127.0.0.1','--port','0']
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == '/config/providers'
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({{'providers':[{{'id':'native'}},{{'id':'local'}}],
                'default':{{'native':'ranked-model','local':'local-default'}}}}).encode())
        def log_message(self, *args): pass
    server=HTTPServer(('127.0.0.1',0),Handler)
    print('opencode server listening on http://127.0.0.1:'+str(server.server_port),flush=True)
    server.serve_forever()
''')
    script.chmod(0o755)
    monkeypatch.setattr(catalog, 'executable', lambda _: str(script))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    state = tmp_path / 'opencode'
    state.mkdir()
    (state / 'model.json').write_text(json.dumps({'recent':[
        {'providerID':'removed','modelID':'stale-model'}]}))
    rows = asyncio.run(catalog.model_choices('opencode'))
    assert [row['id'] for row in rows if row.get('isDefault')] == [expected]


# Windows powershell

@pytest.mark.parametrize(('source', 'bom'), [
    ('stdin', b''),
    ('stdin', codecs.BOM_UTF8),
    ('file', b''),
    ('file', codecs.BOM_UTF8),
    pytest.param('powershell', codecs.BOM_UTF8,
                 marks=pytest.mark.skipif(os.name != 'nt', reason='Windows PowerShell test')),
])
def test_json_input_is_utf8_with_optional_bom(tmp_path, monkeypatch, source, bom):
    title = '窗边的小猫 𠮷🐈?'
    data = '{"payload":{"text":"%s","name":"story.md"}}' % title
    received = []

    def execute(client, kind, payload, versions, preview, *, identity=None):
        received.append(payload)
        return {'status': 'applied'}

    monkeypatch.setattr(cli.Client, 'execute', execute)
    if source == 'stdin':
        result = CliRunner().invoke(cli.app, ['asset', 'write-text', '--file', '-'], input=bom + data.encode())
    else:
        path = tmp_path / 'command.json'
        if source == 'powershell':
            subprocess.run([str(windows_powershell.system_powershell()), '-NoProfile',
                            '-ExecutionPolicy', 'Restricted', '-Command',
                            f"Set-Content -Path command.json -Encoding UTF8 -Value '{data}'"],
                           cwd=tmp_path, capture_output=True, check=True, timeout=10)
            assert path.read_bytes().startswith(bom)
        else:
            path.write_bytes(bom + data.encode())
        result = CliRunner().invoke(cli.app, ['asset', 'write-text', '--file', str(path)])
    assert result.exit_code == 0, result.exception
    assert received == [{'text': title, 'name': 'story.md'}]


def test_json_input_rejects_invalid_utf8_before_dispatch(tmp_path_factory):
    for source in ['stdin', 'file']:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            check_json_input_rejects_invalid_utf8_before_dispatch(tmp_path, monkeypatch, source)


def check_json_input_rejects_invalid_utf8_before_dispatch(tmp_path, monkeypatch, source):
    def execute(*args):
        pytest.fail('invalid input reached the project gateway')

    monkeypatch.setattr(cli.Client, 'execute', execute)
    data = b'{"payload":{"name":"story.md","text":"\xff"}}'
    if source == 'stdin':
        result = CliRunner().invoke(cli.app, ['asset', 'write-text', '--file', '-'], input=data)
    else:
        path = tmp_path / 'command.json'
        path.write_bytes(data)
        result = CliRunner().invoke(cli.app, ['asset', 'write-text', '--file', str(path)])
    assert result.exit_code == 1
    assert isinstance(result.exception, UnicodeDecodeError)


@pytest.mark.skipif(os.name != 'nt', reason='Windows PowerShell test')
def test_powershell_launcher_preserves_command_semantics(tmp_path):
    shell = windows_powershell.system_powershell()
    wrapped = windows_powershell.make_launcher(tmp_path)
    commands = [
        ('using namespace System.Text\n[Encoding]::UTF8.WebName', 0, b'utf-8'),
        ('param([string]$x = "two words")\n$x', 0, b'two words'),
        ("Write-Output ('猫' * 5000).Length", 0, b'5000'),
        ('cmd /d /c exit 23', 1, b''),
        ('exit 23', 23, b''),
        ("cmd /d /c exit 23\n'He said \"hello\"' # trailing comment", 0, b'He said "hello"'),
    ]
    for engine in (shell, wrapped):
        for script, code, output in commands:
            result = subprocess.run([str(engine), '-NoProfile', '-ExecutionPolicy', 'Restricted',
                                     '-Command', script], capture_output=True, timeout=10)
            assert (result.returncode, result.stdout.strip()) == (code, output), result.stderr


@pytest.mark.skipif(os.name != 'nt', reason='Windows process tree test')
def test_powershell_launcher_cancel_kills_child(tmp_path):
    wrapped = windows_powershell.make_launcher(tmp_path)
    marker = tmp_path / 'shell.pid'
    script = "[IO.File]::WriteAllText('shell.pid', [string]$PID); Start-Sleep 60"
    proc = subprocess.Popen([str(wrapped), '-NoProfile', '-Command', script], cwd=tmp_path,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        pid = int(marker.read_text())
    finally:
        if proc.poll() is None:
            subprocess.run(['taskkill', '/pid', str(proc.pid), '/f', '/t'], check=True, capture_output=True)
        proc.wait(timeout=10)
    # taskkill can return before Windows has signaled every descendant handle.
    deadline = time.monotonic() + 5
    while True:
        try:
            assert_process_exited(pid)
            break
        except AssertionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def test_codex_verification_observes_the_account_and_paginated_image_tool_state(tmp_path, monkeypatch):
    script = python_cli(tmp_path / 'cli', f'''#!{sys.executable}
import json, sys
for line in sys.stdin:
    request = json.loads(line)
    method = request['method']
    if method == 'initialized':
        continue
    if method == 'initialize':
        result = {{}}
    elif method == 'config/read':
        result = {{'config': {{'model': 'configured', 'model_provider': 'fixture', 'other': 'ignored'}}}}
    elif method == 'account/read':
        assert request['params'] == {{'refreshToken': False}}
        result = {{'userId': 'fixture-user', 'account': {{'type': 'chatgpt', 'email': 'ignored'}}}}
    elif method == 'experimentalFeature/list':
        if request['params']['cursor'] is None:
            result = {{'data': [{{'name': 'view_image', 'enabled': True}}], 'nextCursor': 'next'}}
        else:
            assert request['params']['cursor'] == 'next'
            result = {{'data': [{{'name': 'image_generation', 'enabled': False}}]}}
    elif method == 'model/list':
        result = {{'data': [{{'model': 'configured', 'displayName': 'Configured', 'inputModalities': ['text', 'image']}}]}}
    else:
        raise AssertionError(method)
    print(json.dumps({{'id': request['id'], 'result': result}}), flush=True)
''')
    script.chmod(0o755)
    monkeypatch.setattr(catalog, 'executable', lambda _: str(script))
    context = {}
    default = asyncio.run(catalog.codex_default_choice(verification_context=context))
    assert default['id'] == 'configured' and default['inputModalities'] == ['text', 'image']
    assert context == {'modelProvider': 'fixture', 'user': 'fixture-user', 'type': 'chatgpt', 'imageGeneration': False}

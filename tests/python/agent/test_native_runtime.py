import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import faulthandler
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
from time import monotonic
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
from process_helpers import assert_process_exited, python_cli

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.agent import native
from opendirector.agent.skills import skills
from opendirector.agent.runtime import AgentRuntimes
from opendirector.agent.context import RunContext
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.chat_completions import ChatCompletions
from opendirector_api.main import create_app

# Includes subprocess/gateway integration; retain the dedicated mocked-model
# bundled CLI regression in Release checks independently of layer selection.
pytestmark = [pytest.mark.cpu, pytest.mark.merge]

FAKE = '''import json, os, subprocess, sys
from pathlib import Path
prompt = sys.stdin.read()
if os.environ.get('TEST_RUNTIME') == 'workbuddy':
 prompt = json.loads(prompt)['message']['content'][0]['text']
assert '3 to 5 distinct suggestions' in prompt, 'missing suggested reply count'
assert 'at most 80 characters per suggestion' in prompt, 'missing suggested reply length limit'
assert '[opendirector-replies]: #' in prompt.splitlines(), 'missing suggested reply marker'
assert 'Segment plan' not in prompt
assert 'Run opendirector capabilities once' in prompt, 'missing single discovery call'
assert 'opendirector --help' not in prompt, 'per-command help discovery contradicts SYSTEM'
if 'Continue plan' in prompt:
 assert ('Save a plan' in prompt) == (os.environ.get('TEST_MISSING_ROLLOUT') == '1')
 runtime = os.environ['TEST_RUNTIME']
 resume_args = {'codex': ['resume', 'test-native', '-'], 'claude': ['--resume', 'test-native'],
                'workbuddy': ['--resume', 'test-native']}
 assert sys.argv[2:] == ([] if os.environ.get('TEST_MISSING_ROLLOUT') == '1' else resume_args.get(runtime, ['--session', 'test-native']))
workspace_marker = Path('.continuation-test')
if 'Continue plan' in prompt:
 assert workspace_marker.read_text() == str(Path.cwd())
else:
 workspace_marker.write_text(str(Path.cwd()))
work = Path(prompt.split('Execution directory: ', 1)[1].split(chr(10), 1)[0])
assert list((work / '.agents/skills').glob('*/SKILL.md'))
(work / 'environment-check.txt').write_text('native execution works')
from typer.testing import CliRunner
from opendirector.cli import app as cli_app
runner = CliRunner()
def run_cli(*arguments):
 completed = runner.invoke(cli_app, list(arguments), prog_name='opendirector')
 assert completed.exit_code == 0, completed.output
 return completed.output
def invoke(*arguments):
 return json.loads(run_cli(*arguments))
assert 'project' in run_cli('--help')
help_text = run_cli('asset', 'write-text', '--help')
assert 'Asset ID' in help_text or 'name' in help_text
operation = '00000000-0000-0000-0000-000000000003'
result = invoke('--operation-id', operation, 'asset', 'write-text', '--name', 'native.md', '--text', 'Native plan')
assert result['status'] == 'applied', result
assert invoke('--operation-id', operation, 'asset', 'write-text', '--name', 'native.md', '--text', 'Native plan') == result
preview = invoke('query', 'asset.preview', '--object-id', '00000000-0000-0000-0000-000000000001')
assert preview['preview']['mimeType'] == 'image/webp', preview
runtime = os.environ['TEST_RUNTIME']
if runtime == 'codex':
 print(json.dumps({'type':'thread.started','thread_id':'test-native'}))
 print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'Native saved.'}}))
elif runtime in {'claude', 'workbuddy'}:
 print(json.dumps({'type':'assistant','session_id':'test-native','message':{'content':[{'type':'text','text':'Native saved.'}]}}))
else:
 print(json.dumps({'type':'text','sessionID':'test-native','part':{'text':'Native saved.'}}))
'''


@pytest.fixture(autouse=True)
def isolated_xdg(tmp_path, monkeypatch):
    for name in ('XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CONFIG_HOME'):
        monkeypatch.setenv(name, str(tmp_path / name))


@pytest.fixture(autouse=True)
def example_skill(tmp_path):
    directory = tmp_path / '.opendirector/skills/od-native-runtime-test-skill'
    directory.mkdir(parents=True)
    (directory / 'SKILL.md').write_text('---\nname: od-native-runtime-test-skill\ndescription: Test replacement planning\n---\nCreate a 24-FPS constant-frame-rate working copy')


def project(client):
    pid = str(uuid4())
    path = f'/api/creation/projects/{pid}'
    assert client.post(path + '/commands', json={'type':'project.create', 'projectId':pid,
        'commandId':str(uuid4()), 'payload':{'name':'Native runtime'}}).status_code == 200
    assert client.post(path + '/open').status_code == 200
    return path




def test_cli_bridge_preserves_utf8_with_legacy_stdio_encoding():
    response = {'name': '场景𠮷'}
    with socket.socket() as listener, ThreadPoolExecutor() as pool:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        listener.settimeout(5)
        def respond():
            with listener.accept()[0] as connection, connection.makefile('rb') as stream:
                request = json.loads(stream.readline())
                assert request['arguments'] == {'type': 'asset.search', 'text': '场景𠮷'}
                assert 'token' not in request
                connection.sendall((json.dumps({'value': response}, ensure_ascii=False) + '\n').encode())
        server = pool.submit(respond)
        script = ('import json; from opendirector.cli import Client; '
                  'c=Client(None,"http://localhost:1",None,None); '
                  'print(json.dumps(c.query("asset.search",text="\u573a\u666f\U00020bb7"))); c.http.close()')
        result = subprocess.run([sys.executable, '-c', script], env={**os.environ,
            'PYTHONIOENCODING': 'cp936', 'OPENDIRECTOR_AGENT_HOST': '127.0.0.1',
            'OPENDIRECTOR_AGENT_PORT': str(listener.getsockname()[1])},
            capture_output=True, check=True, timeout=10)
        server.result()
        assert json.loads(result.stdout) == response


@pytest.mark.parametrize(
    ('runtime', 'missing_rollout'),
    [
        pytest.param('default', False, id='False-default'),
        pytest.param('opencode', False, id='False-opencode'),
        pytest.param('codex', False, id='False-codex'),
        pytest.param('codex', True, id='True-codex'),
        pytest.param('claude', False, id='False-claude'),
        pytest.param('workbuddy', False, id='False-workbuddy'),
    ],
)
def test_native_events_real_cli_and_shared_write(tmp_path, monkeypatch, runtime, missing_rollout):
    monkeypatch.setattr(native, "codex_session_available", lambda _: not missing_rollout)
    monkeypatch.setenv("TEST_MISSING_ROLLOUT", "1" if missing_rollout else "0")
    local = LocalProjects(tmp_path)
    config = ModelConfigs(tmp_path).save('agent','http://localhost:9999/v1','test','',auth_mode='none')
    script = tmp_path / 'fake_cli.py'
    script.write_text(FAKE)
    preview = tmp_path / 'preview.webp'
    preview.write_bytes(b'preview')
    monkeypatch.setattr(CreationAssets, 'preview', lambda self, project_id, asset_id, target:
        {'preview': {'path': str(preview), 'mimeType': 'image/webp'}})
    def command(kind, work, socket, token, model, model_url, catalog, **kwargs):
        return [sys.executable, str(script), "--"], {**os.environ, 'TEST_RUNTIME':kind,
            'PWD':str(kwargs.get('native_directory') or work), **(kwargs.get('bridge_env') or {'OPENDIRECTOR_AGENT_SOCKET':socket})}
    monkeypatch.setattr(native, 'command', command)
    monkeypatch.setattr(native, 'executable', lambda _: sys.executable)
    async def fixture_skills(*args):
        entry = tmp_path / '.opendirector/skills/od-native-runtime-test-skill/SKILL.md'
        return [{'name': 'od-native-runtime-test-skill', 'description': 'Test', 'filePath': str(entry)}]
    monkeypatch.setattr('opendirector_api.agent.skills', fixture_skills)
    with TestClient(create_app(local), headers={'X-OpenDirector-Request':'1','X-OpenDirector-Session':str(uuid4())}) as client:
        path = project(client)
        turn = {'id':str(uuid4()),'runtime':runtime,'runtimeModel':'test-model','text':'Save a plan','skills':['od-native-runtime-test-skill']}
        if runtime == 'default':
            turn['modelId'] = config['id']
        response = client.post(path + '/assistant/turns', json=turn)
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        assert events[-1]['error'] is None, events
        assert events[-1]['conversation']['messages'][-1]['text'] == 'Native saved.'
        snapshot = client.get(path).json()
        assert len(snapshot['assets']) == 1
        activity = next(tool for tool in events[-1]['conversation']['messages'][-1]['tools']
                        if tool['name'] == 'opendirector asset write-text')
        assert activity['arguments']['type'] == 'asset.writeText'
        assert json.loads(activity['result'])['status'] == 'applied'
        assert activity['resultTruncated'] is False
        provenance = snapshot['assets'][0]['provenance']
        assert provenance['agentRunId'] == turn['id']
        if runtime != 'default':
            assert provenance['agentRuntime'] == runtime
            assert provenance['modelSnapshot'] is None
        assert client.get(path + '/changes').json()['events'][-1]['source'] == 'agent'
        trace = next(local.root.rglob(f'*.{"opencode" if runtime == "default" else runtime}.jsonl')).read_text()
        assert 'test-native' in trace
        assert 'Native saved.' in trace
        runtime_root = local.state_dir / 'agent-work'
        project_id = path.rsplit('/', 1)[-1]
        work = runtime_root / project_id / turn['id'] / 'work'
        assert work.is_dir()
        assert (work / 'environment-check.txt').read_text() == 'native execution works'
        assert not list(local.root.rglob('agent-runs/*/work'))
        response = client.post(path + '/assistant/turns', json={**turn, 'id': str(uuid4()), 'text': 'Continue plan'})
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        assert events[-1]['error'] is None, events
        if runtime in {'default', 'opencode'}:
            saved_session = next(local.root.rglob(f'{runtime}-sessions/*/session.json'))
            saved = json.loads(saved_session.read_text())
            assert saved['sessionId'] == 'test-native' and saved['directory'] == str(work)
        workspaces = list((runtime_root / project_id).glob('*/work'))
        assert len(workspaces) == (1 if runtime in {'codex', 'claude', 'workbuddy'} else 2)
        assert all((directory / 'environment-check.txt').read_text() == 'native execution works' for directory in workspaces)



def test_claude_continuation_refreshes_skills_using_real_command(tmp_path, monkeypatch):
    script = python_cli(tmp_path / 'claude fixture', '''import json,sys
from pathlib import Path
prompt = sys.stdin.read()
marker = Path('first-turn.txt')
skill = Path('plugin/skills/od-native-runtime-test-skill/SKILL.md').read_text()
if marker.exists():
 assert sys.argv[sys.argv.index('--resume') + 1] == 'fixture-session'
 assert marker.read_text() == str(Path.cwd())
 assert 'second skill version' in skill
else:
 assert '--resume' not in sys.argv
 assert 'first skill version' in skill
 marker.write_text(str(Path.cwd()))
print(json.dumps({'type':'assistant','session_id':'fixture-session',
 'message':{'content':[{'type':'text','text':'completed'}]}}),flush=True)
''')
    monkeypatch.setattr(native, 'executable', lambda _: str(script))
    directory = tmp_path / 'project'; directory.mkdir()
    entry = tmp_path / '.opendirector/skills/od-native-runtime-test-skill/SKILL.md'
    common = dict(runtime='claude', project_id=uuid4(), session=str(uuid4()),
        conversation_id=uuid4(), directory=directory, config=None, selected_skills=[],
        skills=[{'name': 'od-native-runtime-test-skill', 'filePath': str(entry)}])
    async def closed(): pass
    async def exercise():
        records = []
        messages = []
        for version in ['first', 'second']:
            entry.write_text(version + ' skill version', encoding='utf-8')
            messages.append({'role': 'user', 'content': version})
            run = RunContext(**common, turn_id=uuid4(), messages=list(messages))
            gateway = SimpleNamespace(close=closed)
            events = [event async for event in native.NativeRuntime().stream(run, gateway)]
            assert events == [{'type': 'delta', 'text': 'completed'}]
            records.append(json.loads((run.native_session_path() / 'session.json').read_text()))
            messages.append({'role': 'assistant', 'content': 'completed'})
        assert records[0]['sessionId'] == records[1]['sessionId'] == 'fixture-session'
        assert records[0]['directory'] == records[1]['directory']
        workspaces = list(directory.glob('agent-runs/*/work'))
        assert len(workspaces) == 1
        assert (workspaces[0] / 'plugin/skills/od-native-runtime-test-skill/SKILL.md').read_text() == 'second skill version'
    asyncio.run(exercise())


def test_claude_skill_alias_refuses_to_replace_a_real_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(native, 'executable', lambda _: sys.executable)
    occupied = tmp_path / 'plugin/skills'; occupied.mkdir(parents=True)
    sentinel = occupied / 'keep.txt'; sentinel.write_text('keep')
    with pytest.raises(FileExistsError):
        native.command('claude', tmp_path, 'socket', 'token', None, '', [])
    assert sentinel.read_text() == 'keep'


def test_native_commands_keep_auth_and_restrict_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(native, "executable", lambda _: sys.executable)
    monkeypatch.setattr(native, 'codex_isolation_flags', lambda _: ('--ignore-user-config', '--ignore-rules'))
    for runtime in ('default', 'opencode', 'codex', 'claude'):
        work = tmp_path / runtime
        work.mkdir()
        args, env = native.command(runtime, work, '/tmp/test.sock', 'private-token', 'test-model', 'http://localhost:1', [])
        assert 'private-token' not in ' '.join(args) if runtime == 'opencode' else True
        if runtime == 'codex':
            assert '--ignore-user-config' in args
            assert 'features.shell_tool=true' in args
            assert args[args.index('--sandbox') + 1] == 'workspace-write'
            assert not any('mcp_servers.' in item for item in args)
            assert '--dangerously-bypass-approvals-and-sandbox' not in args
        elif runtime == 'claude':
            assert '--max-turns' not in args
            assert args[args.index('--tools') + 1] == 'Skill,Bash,Read'
            assert '--dangerously-skip-permissions' not in args
        else:
            config = json.loads(env['OPENCODE_CONFIG_CONTENT'])
            assert 'steps' not in config['agent']['opendirector']
            assert config['permission']['*'] == 'deny'
            assert config['permission']['read'] == 'allow'
            assert config['skills']['paths'] == [str(work / '.agents/skills')]
            if runtime == 'default':
                assert config['agent']['title'] == {'disable': True}
            else:
                assert 'title' not in config['agent']


def test_codex_windows_launch_uses_standalone_sandbox_and_keeps_project_bridge(tmp_path, monkeypatch):
    monkeypatch.setattr(native.sys, 'platform', 'win32')
    monkeypatch.setattr(native, 'executable', lambda _: sys.executable)
    monkeypatch.setattr(native, 'codex_isolation_flags', lambda _: ())
    monkeypatch.setenv('CODEX_WINDOWS_REGISTERED_CORE', '1')
    monkeypatch.setenv('CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY', 'DesktopRegistration')
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:1080')
    bridge = {'OPENDIRECTOR_AGENT_HOST': '127.0.0.1', 'OPENDIRECTOR_AGENT_PORT': '8001'}

    args, env = native.command('codex', tmp_path, '', 'token', None, '', [], bridge_env=bridge)

    assert 'CODEX_WINDOWS_REGISTERED_CORE' not in env
    assert 'CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY' not in env
    assert os.environ['CODEX_WINDOWS_REGISTERED_CORE'] == '1'
    assert env['HTTPS_PROXY'] == 'http://127.0.0.1:1080'
    assert all(env[key] == value for key, value in bridge.items())
    assert Path(env['PATH'].split(os.pathsep)[0]) == tmp_path / '.opendirector-bin'
    assert args[args.index('--sandbox') + 1] == 'workspace-write'
    assert 'windows.sandbox="elevated"' in args


def test_codex_only_passes_supported_isolation_flags(tmp_path, monkeypatch):
    binary = str(tmp_path / 'codex')
    monkeypatch.setattr(native, 'executable', lambda _: binary)
    monkeypatch.setattr(native, '_CODEX_ISOLATION', {})
    monkeypatch.setattr(native.subprocess, 'run', lambda *args, **kwargs:
        SimpleNamespace(stdout=b'Options:\n      --ephemeral\n      --ignore-user-config\n      --ignore-rules\n', stderr=b''))
    args, _ = native.command('codex', tmp_path, '', 'token', None, '', [])
    assert '--ephemeral' not in args
    assert '--ignore-user-config' in args
    assert '--ignore-rules' in args


def test_codex_inherits_windows_system_proxy_without_overriding_explicit_proxy(monkeypatch):
    monkeypatch.setattr(native, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(native, 'getproxies', lambda: {'https': 'http://127.0.0.1:8001'})
    monkeypatch.delenv('HTTPS_PROXY', raising=False)
    monkeypatch.delenv('ALL_PROXY', raising=False)
    assert native.codex_environment()['HTTPS_PROXY'] == 'http://127.0.0.1:8001'
    assert 'HTTPS_PROXY' not in os.environ
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:8002')
    assert native.codex_environment()['HTTPS_PROXY'] == 'http://127.0.0.1:8002'


@pytest.mark.parametrize('platform', ['win32', 'linux', 'darwin'])
def test_codex_isolation_preserves_windows_workspace_sandbox(tmp_path, monkeypatch, platform):
    monkeypatch.setattr(native, 'sys', SimpleNamespace(platform=platform))
    monkeypatch.setattr(native, 'executable', lambda _: 'codex')
    monkeypatch.setattr(native, 'codex_isolation_flags', lambda _: ('--ignore-user-config', '--ignore-rules'))
    args, _ = native.command('codex', tmp_path, '', '', None, '', [])
    assert ('windows.sandbox="elevated"' in args) == (platform == 'win32')
    assert args[args.index('--sandbox') + 1] == 'workspace-write'
    assert '--dangerously-bypass-approvals-and-sandbox' not in args


def test_codex_terminal_authentication_error_without_turn_completion():
    notice = {'type': 'error', 'error': {'codexErrorInfo': 'unauthorized'}}
    native.check_cli_login('codex', notice)
    native.check_cli_login('codex', {**notice, 'willRetry': True})
    with pytest.raises(ProjectError) as error:
        native.check_cli_login('codex', {**notice, 'willRetry': False})
    assert error.value.code == 'agent_cli_login'


def test_codex_reconnect_does_not_end_turn():
    assert native.text_events('codex', {'type': 'error', 'message': 'Reconnecting...'}) == []
    assert native.text_events('codex', {'type': 'error', 'error': {'codexErrorInfo': 'unauthorized'}}) == []
    assert native.text_events('codex', {'type': 'item.completed', 'item': {
        'type': 'agent_message', 'text': 'Connected'}}) == [{'type': 'delta', 'text': 'Connected'}]
    with pytest.raises(ProjectError):
        native.text_events('codex', {'type': 'turn.failed'})


def test_an_event_matches_its_runtime_contract():
    assert native.event_like('opencode', {'type': 'text', 'part': {'text': ''}})
    assert not native.event_like('opencode', {'type': 'text'})
    assert not native.event_like('opencode', {'type': 'text', 'part': {}})
    assert not native.event_like('opencode', {'type': 'text', 'part': {'text': None}})
    assert not native.event_like('opencode', {'type': 'text', 'part': {'text': 3}})
    assert not native.event_like('opencode', {'type': 'info', 'message': 'telemetry disabled'})
    assert native.event_like('codex', {'type': 'item.completed', 'item': {
        'type': 'agent_message', 'text': ''}})
    assert not native.event_like('codex', {'type': 'item.completed'})
    assert native.event_like('claude', {'type': 'assistant', 'message': {'content': []}})
    assert native.event_like('claude', {'type': 'assistant', 'message': {'content': [
        {'type': 'text', 'text': 'hello'}, {'type': 'tool_use', 'id': 't1', 'name': 'read', 'input': {}}]}})
    assert not native.event_like('claude', {'type': 'assistant'})
    assert not native.event_like('claude', {'type': 'assistant', 'message': 'not-an-object'})
    assert not native.event_like('claude', {'type': 'assistant', 'message': {'content': ['not-a-part']}})
    assert not native.event_like('claude', {'type': 'assistant', 'message': {'content': [{'type': 'text'}]}})
    assert native.event_like('pi', {'type': 'message_end', 'message': {'role': 'assistant'}})
    assert not native.event_like('pi', {'type': 'message_end'})
    assert native.event_like('antigravity', {'event': 'result', 'result': {}})
    assert not native.event_like('antigravity', {'event': 'heartbeat'})


@pytest.mark.parametrize('runtime,mode,events', [
    ('pi', mode, [
        dict(type='session', id='new'),
        dict(type='agent_end', messages=[dict(role='assistant', stopReason='length', content=[])]),
    ]) for mode in ('ask', 'auto')
] + [
    ('codex', 'auto', [
        dict(type='thread.started', thread_id='new'),
        dict(type='item.completed', item=dict(type='agent_message', text='partial')),
        dict(type='turn.failed'),
    ]),
    ('claude', 'auto', [
        dict(type='assistant', session_id='new', message=dict(content=[dict(type='text', text='partial')])),
        dict(type='result', is_error=True),
    ]),
    ('opencode', 'auto', [
        dict(type='text', sessionID='new', part=dict(text='partial')),
        dict(type='error', error=dict(message='failed')),
    ]),
])
def test_failed_turn_does_not_save_native_session(tmp_path, monkeypatch, runtime, mode, events):
    from opendirector.infrastructure.creation_projects import CreationProjects
    run = RunContext(runtime=runtime, project_id=uuid4(), turn_id=uuid4(),
        session=str(uuid4()), conversation_id=uuid4(), runtime_model='test-model',
        directory=tmp_path, config=None, selected_skills=[], mode=mode,
        task_stage='planning' if mode == 'ask' else 'running',
        messages=[{'role': 'user', 'content': 'first'}])
    source = 'print(' + repr('\n'.join(map(json.dumps, events))) + ')'
    monkeypatch.setattr(native, 'command', lambda *args, **kwargs:
        ([sys.executable, '-c', source], dict(os.environ)))
    instance = AgentRuntimes(CreationProjects(LocalProjects(tmp_path)), None, ModelConfigs(tmp_path))

    async def consume():
        deltas = []
        with pytest.raises(ProjectError) as error:
            async for event in instance.stream(run):
                if event['type'] == 'delta':
                    deltas.append(event['text'])
                    await asyncio.sleep(0.2)
        if runtime == 'pi':
            assert error.value.code == 'pi_context_limit'
        else:
            assert deltas == ['partial']
            assert '运行失败' in str(error.value)

    asyncio.run(consume())
    assert not (run.native_session_path() / 'session.json').exists()


@pytest.mark.parametrize('identities', [['unexpected'], ['original', 'unexpected']])
def test_opencode_resume_rejects_unexpected_or_changing_session_ids(tmp_path, monkeypatch, identities):
    from opendirector.infrastructure.creation_projects import CreationProjects
    run = RunContext(runtime='opencode', project_id=uuid4(), turn_id=uuid4(),
        session=str(uuid4()), conversation_id=uuid4(), runtime_model='test-model',
        directory=tmp_path, config=None, selected_skills=[],
        messages=[{'role': 'user', 'content': 'first'}, {'role': 'assistant', 'content': 'answer'},
                  {'role': 'user', 'content': 'continue'}])
    saved = run.native_session_path() / 'session.json'
    saved.parent.mkdir(parents=True)
    engine_directory = tmp_path / 'agent-runs' / str(uuid4()) / 'work'
    engine_directory.mkdir(parents=True)
    previous = dict(sessionId='original', messages=2, directory=str(engine_directory),
                    selection=dict(model='test-model', thinking='auto'))
    saved.write_text(json.dumps(previous))
    source = 'import json; ' + '; '.join('print(' + repr(json.dumps(dict(
        type='text', sessionID=identity, part=dict(text='output')))) + ')' for identity in identities)
    monkeypatch.setattr(native, 'command', lambda *args, **kwargs:
        ([sys.executable, '-c', source], dict(os.environ)))
    instance = AgentRuntimes(CreationProjects(LocalProjects(tmp_path)), None, ModelConfigs(tmp_path))
    async def consume():
        with pytest.raises(ProjectError, match='会话 ID'):
            async for _ in instance.stream(run):
                pass
    asyncio.run(consume())
    assert json.loads(saved.read_text()) == previous


def isolated_worker_launch(
    tmp_path: Path, node_id: str, extra_env: dict[str, str] | None = None
) -> tuple[list[str], dict[str, str]]:
    env = {**os.environ, **(extra_env or {}), 'OPENDIRECTOR_REAL_CLI_WORKER': '1'}
    args = [sys.executable, '-m', 'pytest', node_id, '-s', '-q']
    state = tmp_path / 'worker-state'
    paths = {
        'TMPDIR': 'tmp',
        'TMP': 'tmp',
        'TEMP': 'tmp',
        'XDG_DATA_HOME': 'data',
        'XDG_STATE_HOME': 'state',
        'XDG_CACHE_HOME': 'cache',
        'XDG_CONFIG_HOME': 'config',
        'PYTEST_DEBUG_TEMPROOT': 'workers',
    }
    if os.name != 'nt':
        paths.update(HOME='home', XDG_RUNTIME_DIR='runtime')
    for variable, name in paths.items():
        path = state / name
        path.mkdir(parents=True, exist_ok=True)
        env[variable] = str(path)
    if os.name != 'nt':
        Path(env['XDG_RUNTIME_DIR']).chmod(0o700)
    env['OPENDIRECTOR_WORKER_STATE_ISOLATED'] = '1'
    return [*args, '--basetemp', str(state / 'pytest')], env


@pytest.fixture
def real_opencode_worker(tmp_path, monkeypatch, request):
    """Bound real CLI cases in isolated workers and clean up owned processes."""
    if os.environ.get('OPENDIRECTOR_REAL_CLI') != '1':
        pytest.skip('Set OPENDIRECTOR_REAL_CLI=1 to run the bundled CLI integration')
    assert native.executable('default') is not None, 'Bundled OpenCode is not installed'
    timeout = 105 if 'windows_unicode_pipeline' in request.node.name else 60
    if os.environ.get('OPENDIRECTOR_REAL_CLI_WORKER') != '1':
        args, env = isolated_worker_launch(tmp_path, request.node.nodeid)
        result = subprocess.run(args, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=timeout + 30)
        assert result.returncode == 0, result.stdout
        return False

    if os.getenv('OPENDIRECTOR_WORKER_STATE_ISOLATED') != '1':
        for name in ('XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME'):
            monkeypatch.setenv(name, str(tmp_path / name.lower()))
    from opendirector.agent.process import _signal_tree
    processes = []
    spawn = asyncio.create_subprocess_exec
    async def tracked_spawn(*args, **kwargs):
        process = await spawn(*args, **kwargs)
        processes.append((process, kwargs.get('start_new_session', False), asyncio.get_running_loop()))
        stage = 'run' if 'run' in args else 'skill_catalog' if 'skill' in args else 'other'
        print(f'OpenCode trace {monotonic():.3f} process.spawn pid={process.pid} stage={stage}', flush=True)
        if os.environ.get('OPENDIRECTOR_TEST_CLI_STALL') and 'run' in args:
            Path(os.environ['OPENDIRECTOR_TEST_CLI_STALL']).write_text(str(process.pid))
            await asyncio.Event().wait()
        return process
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', tracked_spawn)
    def timed_out():
        print(f'OpenCode trace {monotonic():.3f} watchdog.fired', flush=True)
        print('Real OpenCode integration timed out; thread stacks:', file=sys.stderr, flush=True)
        faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
        pending = []
        for process, group, loop in reversed(processes.copy()):
            print(f'OpenCode subprocess {process.pid}: returncode={process.returncode}', file=sys.stderr, flush=True)
            if sys.platform == 'linux' and process.returncode is None:
                for task in Path(f'/proc/{process.pid}/task').glob('*/children'):
                    with suppress(OSError):
                        for child in task.read_text().split():
                            with suppress(OSError):
                                state = Path(f'/proc/{child}/stat').read_text().rsplit(') ', 1)[1].split()[0]
                                print(f'OpenCode child {child}: state={state}', file=sys.stderr, flush=True)
            if process.returncode is None:
                pending.append((process, loop))
                try:
                    if group:
                        _signal_tree(process, force=True)
                    else:
                        process.kill()
                except ProcessLookupError:
                    pass
                except (OSError, subprocess.SubprocessError) as error:
                    print(f'Could not stop CLI process {process.pid}: {error}', file=sys.stderr, flush=True)
        for process, loop in pending:
            if not loop.is_running():
                continue
            waiter = asyncio.run_coroutine_threadsafe(process.wait(), loop)
            try:
                returncode = waiter.result(timeout=2)
            except TimeoutError:
                waiter.cancel()
                print(f'OpenCode subprocess {process.pid}: wait timed out', file=sys.stderr, flush=True)
                continue
            if sys.platform == 'linux' and Path(f'/proc/{process.pid}').exists():
                print(f'OpenCode subprocess {process.pid}: still present in /proc after wait', file=sys.stderr, flush=True)
                continue
            print(f'Reaped OpenCode subprocess {process.pid}: returncode={returncode}', file=sys.stderr, flush=True)
        os._exit(1)
    watchdog = threading.Timer(10 if os.environ.get('OPENDIRECTOR_TEST_CLI_STALL') else timeout, timed_out)
    watchdog.daemon = True
    watchdog.start()
    request.addfinalizer(watchdog.cancel)
    return True


@pytest.mark.parametrize('reasoning', [False, True], ids=['plain', 'thinking'])
def test_real_opencode_default_hello_saves_direct_reply(tmp_path, monkeypatch, real_opencode_worker, reasoning):
    if not real_opencode_worker:
        return
    requests = []
    reply = 'Hello! How can I help?'

    class GreetingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            deltas = [{'role': 'assistant', 'content': ''}]
            if reasoning:
                deltas.append({'reasoning_content': 'A greeting needs no project tools.'})
            deltas.extend([{'content': 'Hello! '}, {'content': 'How can I help?'}])
            for delta in [*deltas, {}]:
                chunk = {'id': 'hello', 'object': 'chat.completion.chunk', 'created': 1,
                    'model': 'test-model', 'choices': [{'index': 0, 'delta': delta,
                        'finish_reason': None if delta else 'stop'}]}
                frame = ('data: ' + json.dumps(chunk) + '\n\n').encode()
                for index in range(0, len(frame), 7):
                    yield frame[index:index + 7]
                await asyncio.sleep(.01)
            yield b'data: [DONE]\n\n'

    def model(request):
        # Count every provider call, including title generation and retries.
        requests.append(json.loads(request.content))
        assert request.headers['authorization'] == 'Bearer server-only-key'
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=GreetingStream())

    async def no_skills(*args):
        return []
    monkeypatch.setattr('opendirector_api.agent.skills', no_skills)
    local = LocalProjects(tmp_path)
    config = ModelConfigs(tmp_path).save('agent', 'http://test.invalid/v1', 'test-model', 'server-only-key')
    provider = ChatCompletions(httpx.MockTransport(model))
    with TestClient(create_app(local, chat_provider=provider), headers={
            'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}) as client:
        path = project(client)
        assert client.get(path + '/assistant').json()['messages'] == []
        turn = {'id': str(uuid4()), 'runtime': 'default', 'modelId': config['id'], 'text': 'hello'}
        response = client.post(path + '/assistant/turns', json=turn)
        assert response.status_code == 200
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        assert events[-1]['type'] == 'end' and events[-1]['error'] is None, events
        assert ''.join(event['text'] for event in events if event['type'] == 'delta') == reply
        assert not any(event['type'] == 'tool' for event in events)
        assert len(requests) == 1
        # Keep the production tool surface available: the test must not achieve
        # zero calls by disabling tools or forcing tool_choice=none.
        assert requests[0]['tool_choice'] == 'auto'
        assert any(tool['function']['name'] == 'bash' for tool in requests[0]['tools'])
        saved = client.get(path + '/assistant').json()
        assert len(saved['messages']) == 2
        assert saved['messages'][0]['text'] == 'hello'
        summaries = client.get(path + '/assistant/conversations').json()['items']
        assert len(summaries) == 1 and summaries[0]['title'] == 'hello'
        assistant = saved['messages'][-1]
        assert assistant['text'] == reply and assistant['status'] == 'complete'
        assert assistant.get('tools', []) == []
        conversations_root = next(local.root.glob('**/agent-runs/conversations'))
        state = json.loads((conversations_root / 'state.json').read_text(encoding='utf-8'))
        stream = conversations_root / 'streams' / f"{state['activeId']}.jsonl"
        blocks = [json.loads(line) for line in stream.read_text(encoding='utf-8').splitlines() if line]
        from opendirector.agent.conversations import _fold_blocks
        disk_messages, _ = _fold_blocks(blocks)
        assert disk_messages == saved['messages']
        snapshot = client.get(path).json()
        assert snapshot['assets'] == [] and snapshot['jobs'] == []
        trace = next(local.root.rglob(f"{turn['id']}.opencode.jsonl"))
        native_events = [json.loads(line).get('native', {}) for line in trace.read_text(encoding='utf-8').splitlines()]
        assert not any(event.get('type') == 'tool_use' for event in native_events)
        assert sum(event.get('type') == 'step_finish' for event in native_events) == 1
        model_trace = next(local.root.rglob(f"{turn['id']}.model.jsonl"))
        model_events = [json.loads(line) for line in model_trace.read_text(encoding='utf-8').splitlines()]
        assert sum(event['event'] == 'model.request' for event in model_events) == 1
        assert sum(event['event'] == 'model.completed' for event in model_events) == 1
        # Replaying an accepted turn must not submit another provider request.
        assert '已接受' in client.post(path + '/assistant/turns', json=turn).text
        assert len(requests) == 1
        assert client.get(path + '/assistant').json()['messages'] == saved['messages']


@pytest.mark.parametrize("runtime", ["default"])
@pytest.mark.parametrize("resume", [False, True])
def test_real_opencode_native_skill_and_gateway_write(tmp_path, runtime, resume, monkeypatch, real_opencode_worker):
    if not real_opencode_worker:
        return
    requests = []
    write_receipts = []
    def model(request):
        payload = json.loads(request.content)
        if payload.get('tools'):
            requests.append(payload)
        assert request.headers['authorization'] == 'Bearer server-only-key'
        count = len(requests)
        print(f'stage: model request {count} (tools={bool(payload.get("tools"))})', flush=True)
        if not payload.get('tools'):
            call = None
        elif count == 1:
            assert any(tool['function']['name'] == 'skill' for tool in payload['tools'])
            call = {'name':'skill','arguments':json.dumps({'name':'od-native-runtime-test-skill'})}
        elif count == 2:
            assert 'Create a 24-FPS constant-frame-rate working copy' in json.dumps(payload['messages'])
            assert not any('opendirector_' in tool['function']['name'] for tool in payload['tools'])
            call = {'name': 'bash', 'arguments': json.dumps({
                'command': "opendirector asset write-text --name real-native.md --text 'Real OpenCode plan'",
                'description': 'Register the plan in the project'})}
        else:
            if count == 3:
                receipt = json.loads(next(message['content'] for message in payload['messages']
                    if message.get('role') == 'tool' and message.get('tool_call_id') == 'call-2'))
                assert receipt['status'] == 'applied'
                write_receipts.append(receipt)
            call = None
        delta = {'tool_calls':[{'index':0,'id':f'call-{count}','type':'function','function':call}]} if call else {'content':'OpenCode ready.'}
        chunk = {'id':f'completion-{count}','object':'chat.completion.chunk','created':1,'model':'test-model',
            'choices':[{'index':0,'delta':delta,'finish_reason':None}]}
        finish = {**chunk,'choices':[{'index':0,'delta':{},'finish_reason':'tool_calls' if call else 'stop'}]}
        reasoning = {**chunk, 'choices': [{'index': 0,
            'delta': {'reasoning_content': 'Check the request.'}, 'finish_reason': None}]}
        return httpx.Response(200,headers={'content-type':'text/event-stream'},content=(
            'data: '+json.dumps(reasoning)+'\n\ndata: '+json.dumps(chunk)+'\n\ndata: '+json.dumps(finish)+'\n\ndata: [DONE]\n\n').encode())
    local = LocalProjects(tmp_path)
    config = ModelConfigs(tmp_path).save('agent','http://test.invalid/v1','test-model','server-only-key')
    provider = ChatCompletions(httpx.MockTransport(model))
    with TestClient(create_app(local, chat_provider=provider), headers={'X-OpenDirector-Request':'1','X-OpenDirector-Session':str(uuid4())}) as client:
        path = project(client)
        print('stage: discover skills', flush=True)
        catalog = client.get(path + '/assistant/skills').json()
        assert 'od-native-runtime-test-skill' in {item['name'] for item in catalog}
        assert all(set(item) == {'name', 'description', 'source'} for item in catalog)
        assert client.put(path + '/assistant/draft', json={'draft': 'Save a plan', 'skills': ['od-native-runtime-test-skill'],
            'harnessModels': {'codex': 'test-model'}}).status_code == 200
        turn = {'id':str(uuid4()), 'modelId':config['id'], 'runtime':runtime,
            'text':'Use the skill and save a plan.', 'skills':['od-native-runtime-test-skill']}
        print('stage: fresh turn', flush=True)
        response = client.post(path + '/assistant/turns', json=turn)
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        assert events[-1]['error'] is None, events
        assert events[-1]['conversation']['messages'][-1]['text'] == 'OpenCode ready.'
        assets = client.get(path).json()['assets']
        assert len(assets) == 1 and assets[0]['name'] == 'real-native.md'
        assert len(write_receipts) == 1
        assert assets[0]['id'] == write_receipts[0]['assetId']
        assert len(requests) == 3
        saved = client.get(path + '/assistant').json()
        assert saved['skills'] == []
        assert saved['harnessModels'] == {'codex': 'test-model'}
        assert len(saved['messages']) == 2
        assert '已接受' in client.post(path + '/assistant/turns', json=turn).text
        assert len(client.get(path).json()['assets']) == 1
        assert len(requests) == 3
        assert 'server-only-key' not in next(local.root.rglob('*.opencode.jsonl')).read_text()
        if not resume:
            return
        print('stage: resumed turn', flush=True)
        response = client.post(path + '/assistant/turns', json={**turn, 'id': str(uuid4()), 'text': 'Continue the plan.'})
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        assert events[-1]['error'] is None, events
        assert len(requests) == 4
        messages = requests[-1]['messages']
        assert 'OpenCode ready.' in json.dumps(messages[:-1])
        assert 'Continue the plan.' in json.dumps(messages[-1])
        assert 'Use the skill and save a plan.' not in json.dumps(messages[-1])
        # A new turn retains the native session and its complete transcript.
        traces = list(local.root.rglob('*.opencode.jsonl'))
        ids = [{json.loads(line)['native']['sessionID']
                for line in trace.read_text(encoding='utf-8').splitlines()
                if json.loads(line).get('native', {}).get('sessionID')} for trace in traces]
        assert len(ids) == 2 and all(len(value) == 1 for value in ids)
        assert ids[0] == ids[1]


@pytest.mark.skipif(os.name != 'nt' or os.environ.get('OPENDIRECTOR_REAL_WINDOWS_PIPELINE') != '1',
    reason='Set OPENDIRECTOR_REAL_WINDOWS_PIPELINE=1 to qualify OpenCode on Windows PowerShell 5.1')
@pytest.mark.parametrize('runtime', ['default', 'opencode'])
def test_real_opencode_windows_unicode_pipeline(tmp_path, monkeypatch, real_opencode_worker, runtime, request):
    if not real_opencode_worker:
        return
    from opendirector.agent.windows_powershell import system_powershell
    from opendirector.infrastructure.creation_projects import CreationProjects

    monkeypatch.setenv('SHELL', str(system_powershell()))
    monkeypatch.delenv('PSModulePath', raising=False)
    monkeypatch.setenv('PSExecutionPolicyPreference', 'Restricted')
    monkeypatch.setenv('PYTHONUTF8', '0')
    monkeypatch.delenv('PYTHONIOENCODING', raising=False)
    local = LocalProjects(tmp_path)
    configs = ModelConfigs(tmp_path)
    config = configs.save('agent', 'http://test.invalid/v1', 'test-model', 'server-only-key')
    image = configs.save('image', 'http://test.invalid/v1', 'test-image', '', auth_mode='none')
    prompts = ('第一镜：窗边的猫\n第二镜：𠮷 🐈? "推近"', '窗边的猫说：\'再来一次\'\n𠮷 🐈?')
    expected_nodes = {}
    expected_assets = {}
    sessions = []
    tool_commands = []
    requests = []

    def pipeline(payload, command):
        body = json.dumps({'payload': payload}, ensure_ascii=False).replace("'", "''")
        return f"'{body}' | opendirector {command} --file -"

    def model(request):
        payload = json.loads(request.content)
        if not payload.get('tools'):
            return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=(
                'data: {"id":"title","choices":[{"index":0,"delta":{"content":"Storyboard"},"finish_reason":"stop"}]}\n\n'
                'data: [DONE]\n\n'))
        messages = payload['messages']
        index = len(requests)
        requests.append(messages)
        if index % 2 == 0:
            content = messages[-1]['content']
            assert 'Use opendirector for project changes.\n' in content
            assert 'OutputEncoding' not in json.dumps(messages)
            work = content.split('Execution directory: ', 1)[1].splitlines()[0]
            command = tool_commands[index // 2]
            delta = {'tool_calls': [{'index': 0, 'id': f'write-{index}', 'type': 'function',
                'function': {'name': 'bash', 'arguments': json.dumps({
                    'command': command, 'workdir': work, 'description': 'Save a Chinese storyboard'})}}]}
        else:
            delta = {'content': 'Saved.'}
        chunk = {'id': f'completion-{index}', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'test-model'}
        frames = [dict(chunk, choices=[{'index': 0, 'delta': delta, 'finish_reason': None}]),
                  dict(chunk, choices=[{'index': 0, 'delta': {}, 'finish_reason': 'stop' if index % 2 else 'tool_calls'}])]
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
            content=''.join(f'data: {json.dumps(frame)}\n\n' for frame in frames) + 'data: [DONE]\n\n')

    setup = (
        "$ErrorActionPreference = 'Stop'\n"
        "if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) { throw 'Expected 5.1' }\n"
        "if ($env:PSExecutionPolicyPreference -ne 'Restricted') { throw 'Expected Restricted' }\n"
        "if ($env:PYTHONUTF8 -ne '0' -or (Test-Path Env:PYTHONIOENCODING)) { throw 'Expected legacy Python defaults' }\n"
        "[IO.File]::WriteAllText((Join-Path $PWD.Path 'policy-probe.ps1'), 'exit 19')\n"
        "try { & .\\policy-probe.ps1; throw 'Expected scripts to be blocked' } "
        "catch [System.Management.Automation.PSSecurityException] {}\n"
        "$launcher = (Get-Command opendirector).Source\n"
        "if ($launcher -ne (Join-Path $PWD.Path '.opendirector-bin\\opendirector.cmd')) { throw 'Wrong launcher' }\n"
        "Write-Output \"PS 5.1 Restricted $launcher\"\n"
        "opendirector --help\n"
        "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n"
        "$ErrorActionPreference = 'Continue'\n"
        "opendirector asset write-text --unknown-option 2>$null\n"
        "if ($LASTEXITCODE -ne 2) { throw 'Wrong CLI exit code' }\n"
        "$ErrorActionPreference = 'Stop'\n"
    )
    if runtime == 'opencode':
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        if native.executable('opencode') is None:
            pytest.skip('External OpenCode is not installed')

        class FixtureProvider(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                response = model(httpx.Request('POST', 'http://localhost/v1/chat/completions', content=body))
                self.send_response(response.status_code)
                self.send_header('Content-Type', response.headers['content-type'])
                self.send_header('Content-Length', str(len(response.content)))
                self.end_headers()
                self.wfile.write(response.content)

        server = ThreadingHTTPServer(('127.0.0.1', 0), FixtureProvider)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop_fixture():
            server.shutdown()
            server.server_close()
            thread.join()

        request.addfinalizer(stop_fixture)
        settings = tmp_path / 'config'
        monkeypatch.setenv('XDG_CONFIG_HOME', str(settings))
        opencode_config = settings / 'opencode' / 'opencode.json'
        opencode_config.parent.mkdir(parents=True)
        opencode_config.write_text(json.dumps({
            'shell': str(system_powershell()),
            'small_model': 'fixture/test-model',
            'provider': {'fixture': {'npm': '@ai-sdk/openai-compatible', 'name': 'Test provider',
                'options': {'baseURL': f'http://127.0.0.1:{server.server_port}/v1', 'apiKey': 'test-key'},
                'models': {'test-model': {'name': 'Test model'}}}},
        }), encoding='utf-8')

    provider = ChatCompletions(httpx.MockTransport(model))
    with TestClient(create_app(local, chat_provider=provider), headers={
            'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}) as client:
        path = project(client)
        pid = path.rsplit('/', 1)[-1]
        for index, prompt in enumerate(prompts):
            spec_id, item_id = str(uuid4()), str(uuid4())
            title = f'窗边的小猫 🐈 {index + 1}'
            name = f'分镜 {index + 1}.md'
            node = {
                'spec': {'id': spec_id, 'projectId': pid, 'kind': 'image', 'purpose': 'generation',
                         'modelConfigId': image['id'], 'prompt': prompt, 'parameters': {'size': '1024x1024'}},
                'item': {'id': item_id, 'projectId': pid, 'kind': 'image', 'title': title,
                         'position': {'x': 0, 'y': 0}, 'width': 512, 'height': 512,
                         'binding': {'role': 'generation', 'objectRef': {'id': spec_id}}},
            }
            expected_nodes[item_id] = (title, prompt)
            expected_assets[name] = prompt.encode()
            tool_commands.append(
                ('using namespace System.Text\n' if index else '') + setup
                + pipeline(node, 'canvas create-generation') + '\n'
                + "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n"
                + pipeline({'name': name, 'text': prompt}, 'asset write-text') + '\n'
                + "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n"
                + "Write-Output 'CLI project snapshot:'\n"
                + 'opendirector project show')
            turn = {'id': str(uuid4()), 'runtime': runtime, 'modelId': config['id'],
                    **({'runtimeModel': 'fixture/test-model'} if runtime == 'opencode' else {}),
                    'text': f'保存第 {index + 1} 个分镜，暂时不用出图。'}
            response = client.post(path + '/assistant/turns', json=turn)
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
            assert response.status_code == 200 and events[-1]['error'] is None, events
            trace = next(local.root.rglob(f"{turn['id']}.opencode.jsonl"))
            event, = [native_event for line in trace.read_text(encoding='utf-8').splitlines()
                      if (native_event := json.loads(line).get('native', {})).get('type') == 'tool_use']
            sessions.append(event['sessionID'])
            shell_call = event['part']
            assert shell_call['state']['input']['command'] == tool_commands[index]
            assert shell_call['state']['metadata']['exit'] == 0, shell_call
            output = shell_call['state'].get('output', '')
            assert 'PS 5.1 Restricted' in output and 'opendirector.cmd' in output and 'Usage:' in output, shell_call
            assert output.count('"status": "applied"') == 2, shell_call
            _, marker, raw_snapshot = output.partition('CLI project snapshot:')
            assert marker, shell_call
            reported = json.loads(raw_snapshot)
            item = next(item for item in reported['canvasItems'] if item['id'] == item_id)
            spec = next(spec for spec in reported['generationSpecs'] if spec['id'] == item['binding']['objectRef']['id'])
            assert (item['title'], spec['prompt']) == (title, prompt)

    assert len(requests) == len(prompts) * 2
    assert len(set(sessions)) == 1
    snapshot = CreationProjects(LocalProjects(tmp_path)).snapshot(UUID(pid))
    prompts_by_id = {str(spec.id): spec.prompt for spec in snapshot.generationSpecs}
    nodes = {str(item.id): (item.title, prompts_by_id[str(item.binding.objectRef.id)])
             for item in snapshot.canvasItems}
    directory = next(local.root.rglob('project.json')).parent
    assets = {asset.name: (directory / asset.path).read_bytes() for asset in snapshot.assets}
    assert not snapshot.jobs
    assert (nodes, assets) == (expected_nodes, expected_assets)


def test_real_opencode_watchdog_cleans_up_stalled_cli(tmp_path):
    if os.environ.get('OPENDIRECTOR_REAL_CLI') != '1':
        pytest.skip('Set OPENDIRECTOR_REAL_CLI=1 to run the bundled CLI integration')
    if native.executable('default') is None:
        pytest.skip('Bundled OpenCode is not installed')
    marker = tmp_path / 'pid'
    case = f'{__file__}::test_real_opencode_native_skill_and_gateway_write[False-default]'
    args, env = isolated_worker_launch(tmp_path, case, {'OPENDIRECTOR_TEST_CLI_STALL': str(marker)})
    result = subprocess.run(args, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=25)
    assert result.returncode != 0
    assert 'stage: fresh turn' in result.stdout
    assert 'Real OpenCode integration timed out; thread stacks:' in result.stdout
    pid = int(marker.read_text())
    assert f'Reaped OpenCode subprocess {pid}:' in result.stdout, result.stdout
    if sys.platform == 'linux':
        assert not Path(f'/proc/{pid}').exists(), f'OpenCode process {pid} remains in /proc'



@pytest.mark.parametrize('runtime', ['default', 'opencode', 'codex', 'claude'])
def test_cancel_native_process_group(tmp_path, monkeypatch, runtime):
    import signal
    async def check():
        script = tmp_path / 'wait.py'
        marker = tmp_path / 'pid.txt'
        child_marker = marker.with_suffix('.child')
        script.write_text('import os,sys,time,subprocess\nfrom pathlib import Path\n'
            'subprocess.Popen([sys.executable, "-c", '
            '"import os,sys,time; from pathlib import Path; Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)", '
            'str(Path(sys.argv[1]).with_suffix(".child"))])\n'
            'Path(sys.argv[1]).write_text(str(os.getpid()))\nsys.stdin.read()\ntime.sleep(60)\n')
        def command(*args, **kwargs):
            return [sys.executable, str(script), str(marker)], dict(os.environ)
        monkeypatch.setattr(native, 'command', command)
        local = LocalProjects(tmp_path)
        from opendirector.infrastructure.creation_projects import CreationProjects
        instance = AgentRuntimes(CreationProjects(local), None, ModelConfigs(tmp_path))
        async def consume():
            async for _ in instance.stream(RunContext(runtime=runtime, project_id=uuid4(), turn_id=uuid4(), session=str(uuid4()),
                    runtime_model='test-model', directory=tmp_path, config={'modelId':'test', 'apiKey':'', 'url':'http://localhost/v1', 'protocol':'openai'}, messages=[{'role':'user','content':'wait'}], selected_skills=[])):
                pass
        task = asyncio.create_task(consume())
        async with asyncio.timeout(10):
            while not marker.exists() or not child_marker.exists():
                await asyncio.sleep(.02)
        pid = int(marker.read_text())
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async def exited(process: int):
            # The group signal is synchronous, but the grandchild is reaped by
            # init/like a different process; under CI load that can lag.
            deadline = monotonic() + 5
            while True:
                try:
                    assert_process_exited(process)
                    return
                except BaseException:
                    if monotonic() >= deadline:
                        raise
                    await asyncio.sleep(.05)
        await exited(pid)
        await exited(int(child_marker.read_text()))
    asyncio.run(check())


def test_rejects_removed_runtime_and_invalid_selection_before_acceptance(tmp_path):
    local = LocalProjects(tmp_path)
    config = ModelConfigs(tmp_path).save('agent','http://127.0.0.1:1/v1','test','',auth_mode='none')
    with TestClient(create_app(local), headers={'X-OpenDirector-Request':'1','X-OpenDirector-Session':str(uuid4())}) as client:
        path = project(client)
        turn = {'id':str(uuid4()), 'modelId':config['id'], 'text':'hello', 'runtime':'cursor'}
        assert client.post(path + '/assistant/turns', json=turn).status_code == 422
        turn.update(runtime='default', skills=['missing'])
        assert client.post(path + '/assistant/turns', json=turn).status_code == 409
        turn.update(skills=[], assets=[str(uuid4())])
        assert client.post(path + '/assistant/turns', json=turn).status_code == 409
        assert client.get(path + '/assistant').json()['messages'] == []
        assert 'cursor' not in [item['id'] for item in client.get(path + '/assistant/runtimes').json()]


def test_bundled_model_declares_configured_inputs_without_changing_cli_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(native, 'executable', lambda _: sys.executable)
    _, env = native.command('default', tmp_path, '/tmp/socket', 'token', 'vision-agent',
        'http://127.0.0.1:1/v1', [], input_modalities=['text', 'image'])
    config = json.loads(env['OPENCODE_CONFIG_CONTENT'])
    assert config['provider']['opendirector']['models']['vision-agent']['modalities'] == {
        'input': ['text', 'image'], 'output': ['text']}


def test_bundled_launch_reports_incomplete_install(tmp_path, monkeypatch):
    from opendirector.domain.projects import ProjectError
    from opendirector.infrastructure.creation_projects import CreationProjects

    binary = tmp_path / 'opencode.exe'
    binary.write_text('echo "postinstall was not run"\nexit 1\n')
    binary.chmod(0o755)
    monkeypatch.setattr(native, 'executable', lambda _: str(binary))
    instance = AgentRuntimes(CreationProjects(LocalProjects(tmp_path)), None, ModelConfigs(tmp_path))
    async def check():
        with pytest.raises(ProjectError, match='内置 Agent 依赖安装不完整') as caught:
            async for _ in instance.stream(RunContext(runtime='default', project_id=uuid4(),
                    turn_id=uuid4(), session=str(uuid4()), directory=tmp_path,
                    config={'modelId': 'test', 'apiKey': '', 'url': 'http://localhost/v1', 'protocol': 'openai'},
                    messages=[{'role': 'user', 'content': 'hello'}], selected_skills=[])):
                pass
        assert caught.value.code == 'agent_dependency_unavailable'
        assert caught.value.status == 503
    asyncio.run(check())


def test_bundled_launch_reports_missing_git_dependency(tmp_path, monkeypatch):
    from opendirector_api.localization import localized_error_for_language
    from opendirector.infrastructure.creation_projects import CreationProjects

    monkeypatch.setattr(native, 'bundled_engine', lambda: 'opencode')
    monkeypatch.setattr(native, 'executable', lambda _: sys.executable)
    spawn = asyncio.create_subprocess_exec
    async def guarded_spawn(*args, **kwargs):
        if args[0] == 'git':
            raise FileNotFoundError('git')
        return await spawn(*args, **kwargs)
    monkeypatch.setattr(native.asyncio, 'create_subprocess_exec', guarded_spawn)
    instance = AgentRuntimes(CreationProjects(LocalProjects(tmp_path)), None, ModelConfigs(tmp_path))
    async def check():
        with pytest.raises(ProjectError) as caught:
            async for _ in instance.stream(RunContext(runtime='default', project_id=uuid4(),
                    turn_id=uuid4(), session=str(uuid4()), directory=tmp_path,
                    config={'modelId': 'test', 'apiKey': '', 'url': 'http://localhost/v1', 'protocol': 'openai'},
                    messages=[{'role': 'user', 'content': 'hello'}], selected_skills=[])):
                pass
        assert caught.value.code == 'agent_dependency_unavailable'
        assert caught.value.status == 503
        assert 'Git' in str(caught.value) and 'PATH' in str(caught.value)
        assert localized_error_for_language('zh-CN', chinese=str(caught.value),
            status=caught.value.status, code=caught.value.code) == str(caught.value)
        english = localized_error_for_language('en-US', chinese=str(caught.value),
            status=caught.value.status, code=caught.value.code)
        assert 'Git' in english and 'PATH' in english and 'pip install' not in english
    asyncio.run(check())


def test_codex_resume_requires_a_persisted_rollout(tmp_path, monkeypatch):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    session = '01a1b721-ec28-7f33-85a6-0cf1355f6627'
    assert not native.codex_session_available(session)
    rollout = tmp_path / 'sessions' / '2026' / f'rollout-{session}.jsonl'
    rollout.parent.mkdir(parents=True)
    rollout.write_text('{}\n')
    assert native.codex_session_available(session)


def _plain_line_run(tmp_path, monkeypatch, source, config=None, runtime='opencode'):
    from opendirector.infrastructure.creation_projects import CreationProjects
    run = RunContext(runtime=runtime, project_id=uuid4(), turn_id=uuid4(),
        session=str(uuid4()), conversation_id=uuid4(), runtime_model='test-model',
        directory=tmp_path, config=config, selected_skills=[],
        messages=[{'role': 'user', 'content': 'first'}])
    monkeypatch.setattr(native, 'command', lambda *args, **kwargs:
        ([sys.executable, '-c', source], dict(os.environ)))
    instance = AgentRuntimes(CreationProjects(LocalProjects(tmp_path)), None, ModelConfigs(tmp_path))
    async def consume():
        events = []
        async for event in instance.stream(run):
            events.append(event)
        return events
    return asyncio.run(consume())


def test_plain_cli_line_before_events_keeps_the_turn(tmp_path, monkeypatch):
    events = _plain_line_run(tmp_path, monkeypatch,
        'import json\n'
        'print("Warning: telemetry disabled", flush=True)\n'
        'print(json.dumps({"type": "text", "sessionID": "s-1", "part": {"text": "output"}}), flush=True)\n')
    assert [event['text'] for event in events if event['type'] == 'delta'] == ['output']


def test_plain_cli_output_without_events_reports_the_line(tmp_path, monkeypatch):
    with pytest.raises(ProjectError) as caught:
        _plain_line_run(tmp_path, monkeypatch,
            'print("Error: no provider configured for this account", flush=True)\n')
    assert '未返回可识别的输出' in str(caught.value)
    assert 'no provider configured for this account' in str(caught.value)
    assert caught.value.status == 502
    assert caught.value.code == 'agent_cli_output_invalid'


def test_plain_cli_line_never_leaks_the_api_key(tmp_path, monkeypatch):
    with pytest.raises(ProjectError) as caught:
        _plain_line_run(tmp_path, monkeypatch,
            'print("auth failed for secret-key-value", flush=True)\n',
            config={'id': 'c1', 'modelId': 'm', 'apiKey': 'secret-key-value'})
    assert 'secret-key-value' not in str(caught.value)
    assert '[redacted]' in str(caught.value)


def test_a_json_log_line_before_events_keeps_the_turn(tmp_path, monkeypatch):
    events = _plain_line_run(tmp_path, monkeypatch,
        'import json\n'
        'print(json.dumps({"level": "info", "message": "telemetry disabled"}), flush=True)\n'
        'print(json.dumps({"type": "text", "sessionID": "s-1", "part": {"text": "output"}}), flush=True)\n')
    assert [event['text'] for event in events if event['type'] == 'delta'] == ['output']


def test_a_typed_log_line_before_events_keeps_the_turn(tmp_path, monkeypatch):
    events = _plain_line_run(tmp_path, monkeypatch,
        'import json\n'
        'print(json.dumps({"type": "log", "level": "info", "message": "telemetry disabled"}), flush=True)\n'
        'print(json.dumps({"type": "text", "sessionID": "s-1", "part": {"text": "output"}}), flush=True)\n')
    assert [event['text'] for event in events if event['type'] == 'delta'] == ['output']


def test_a_malformed_claude_assistant_event_keeps_the_turn_running(tmp_path, monkeypatch):
    events = _plain_line_run(tmp_path, monkeypatch,
        'import json\n'
        'print(json.dumps({"type": "assistant", '
        '"message": {"content": [{"type": "text"}]}}), flush=True)\n'
        'print(json.dumps({"type": "assistant", '
        '"message": {"content": [{"type": "text", "text": "done"}]}}), flush=True)\n',
        runtime='claude')
    assert [event['text'] for event in events if event['type'] == 'delta'] == ['done']
    [trace] = (tmp_path / 'agent-runs').glob('*.claude.jsonl')
    stored = [json.loads(line) for line in trace.read_text(encoding='utf-8').splitlines()]
    diagnostics = [event['native']['stdout'] for event in stored
                   if event.get('native', {}).get('type') == 'diagnostic' and 'stdout' in event['native']]
    assert any('"assistant"' in text for text in diagnostics)


def test_a_malformed_opencode_text_event_keeps_the_turn_running(tmp_path, monkeypatch):
    events = _plain_line_run(tmp_path, monkeypatch,
        'import json\n'
        'print(json.dumps({"type": "text", "part": {"text": 3}}), flush=True)\n'
        'print(json.dumps({"type": "text", "sessionID": "s-1", '
        '"part": {"text": "done"}}), flush=True)\n')
    assert [event['text'] for event in events if event['type'] == 'delta'] == ['done']
    [trace] = (tmp_path / 'agent-runs').glob('*.opencode.jsonl')
    stored = [json.loads(line) for line in trace.read_text(encoding='utf-8').splitlines()]
    diagnostics = [event['native']['stdout'] for event in stored
                   if event.get('native', {}).get('type') == 'diagnostic' and 'stdout' in event['native']]
    assert any('"part"' in text for text in diagnostics)


def test_a_malformed_opencode_text_event_is_not_counted_as_parsed(tmp_path, monkeypatch):
    with pytest.raises(ProjectError) as caught:
        _plain_line_run(tmp_path, monkeypatch,
            'import json\n'
            'print(json.dumps({"type": "text", "part": {}}), flush=True)\n')
    assert caught.value.code == 'agent_cli_output_invalid'
    assert '"part"' in str(caught.value)


def test_a_truncated_plain_line_is_redacted_before_it_is_trimmed(tmp_path, monkeypatch):
    with pytest.raises(ProjectError) as caught:
        _plain_line_run(tmp_path, monkeypatch,
            'print("x" * 190 + "secret-key-value", flush=True)\n',
            config={'id': 'c1', 'modelId': 'm', 'apiKey': 'secret-key-value'})
    assert 'secret-key' not in str(caught.value)
    assert '[redacted]' in str(caught.value)


def test_multiple_plain_lines_keep_only_the_first_for_the_exit_reason(tmp_path, monkeypatch):
    source = ('import sys\n'
        'sys.stdin.read()\n'
        'print("first warning", flush=True)\n'
        'print("second warning", flush=True)\n'
        'sys.exit(1)\n')
    with pytest.raises(ProjectError) as caught:
        _plain_line_run(tmp_path, monkeypatch, source)
    assert '进程退出' in str(caught.value)
    assert 'first warning' in str(caught.value)
    assert 'second warning' not in str(caught.value)
    [trace] = (tmp_path / 'agent-runs').glob('*.opencode.jsonl')
    stored = trace.read_text(encoding='utf-8')
    assert 'first warning' in stored
    assert 'second warning' in stored


def test_the_stored_trace_redacts_a_truncated_stderr(tmp_path, monkeypatch):
    source = ('import sys\n'
        'sys.stdin.read()\n'
        'sys.stderr.write("y" * 8000 + "\\n" + "secret-key-value" + "\\n" + "z" * 4000)\n'
        'sys.exit(1)\n')
    with pytest.raises(ProjectError):
        _plain_line_run(tmp_path, monkeypatch, source,
            config={'id': 'c1', 'modelId': 'm', 'apiKey': 'secret-key-value'})
    [trace] = (tmp_path / 'agent-runs').glob('*.opencode.jsonl')
    stored = trace.read_text(encoding='utf-8')
    assert '"diagnostic"' in stored
    assert '[redacted]' in stored
    assert 'key-value' not in stored


def test_a_stderr_secret_split_across_reads_is_redacted(tmp_path, monkeypatch):
    source = ('import sys\n'
        'sys.stdin.read()\n'
        'sys.stderr.write("y" * 8180 + "secret-key-value" + "\\n")\n'
        'sys.exit(1)\n')
    with pytest.raises(ProjectError):
        _plain_line_run(tmp_path, monkeypatch, source,
            config={'id': 'c1', 'modelId': 'm', 'apiKey': 'secret-key-value'})
    [trace] = (tmp_path / 'agent-runs').glob('*.opencode.jsonl')
    stored = trace.read_text(encoding='utf-8')
    assert '"diagnostic"' in stored
    assert '[redacted]' in stored
    assert 'key-value' not in stored


EXITING_CLI = '''import sys
sys.stdin.read()
print('error: invalid provider configuration')
sys.exit(1)
'''

QUIET_EXIT_CLI = '''import sys
sys.stdin.read()
print('error: missing ANTHROPIC_API_KEY')
'''

LOG_ONLY_CLI = '''import json, sys
sys.stdin.read()
print(json.dumps({'level': 'error', 'message': 'provider unavailable'}), flush=True)
'''

TYPED_LOG_ONLY_CLI = '''import json, sys
sys.stdin.read()
print(json.dumps({'type': 'log', 'level': 'error', 'message': 'provider unavailable'}), flush=True)
'''

def broken_cli_turn(tmp_path, monkeypatch, script, runtime='opencode', runtime_model='test-model'):
    local = LocalProjects(tmp_path)
    source = tmp_path / 'broken_cli.py'
    source.write_text(script)
    monkeypatch.setattr(native, 'command',
        lambda *args, **kwargs: ([sys.executable, str(source)], dict(os.environ)))
    monkeypatch.setattr(native, 'executable', lambda _: sys.executable)
    with TestClient(create_app(local), headers={'X-OpenDirector-Request': '1',
            'X-OpenDirector-Session': str(uuid4())}) as client:
        path = project(client)
        response = client.post(path + '/assistant/turns', json={'id': str(uuid4()),
            'runtime': runtime, 'runtimeModel': runtime_model, 'text': 'hello'})
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        return path, client, events


def test_a_cli_that_exits_stores_its_own_reason(tmp_path, monkeypatch):
    path, client, events = broken_cli_turn(tmp_path, monkeypatch, EXITING_CLI)
    reply = events[-1]['conversation']['messages'][-1]
    assert reply['errorCode'] == 'agent_cli_exit', reply
    assert 'invalid provider configuration' in reply['error']
    reloaded = client.get(path + '/assistant').json()['messages'][-1]
    assert reloaded['error'] == reply['error']
    assert reloaded['errorCode'] == 'agent_cli_exit'


def test_a_cli_with_no_readable_event_stores_its_own_reason(tmp_path, monkeypatch):
    path, client, events = broken_cli_turn(tmp_path, monkeypatch, QUIET_EXIT_CLI)
    reply = events[-1]['conversation']['messages'][-1]
    assert reply['errorCode'] == 'agent_cli_output_invalid', reply
    assert 'missing ANTHROPIC_API_KEY' in reply['error']


def test_a_cli_that_prints_only_log_json_stores_its_own_reason(tmp_path, monkeypatch):
    path, client, events = broken_cli_turn(tmp_path, monkeypatch, LOG_ONLY_CLI)
    reply = events[-1]['conversation']['messages'][-1]
    assert reply['errorCode'] == 'agent_cli_output_invalid', reply
    assert 'provider unavailable' in reply['error']
    reloaded = client.get(path + '/assistant').json()['messages'][-1]
    assert reloaded['error'] == reply['error']
    assert reloaded['errorCode'] == 'agent_cli_output_invalid'


def test_a_cli_that_prints_only_typed_log_json_stores_its_own_reason(tmp_path, monkeypatch):
    path, client, events = broken_cli_turn(tmp_path, monkeypatch, TYPED_LOG_ONLY_CLI)
    reply = events[-1]['conversation']['messages'][-1]
    assert reply['errorCode'] == 'agent_cli_output_invalid', reply
    assert 'provider unavailable' in reply['error']
    reloaded = client.get(path + '/assistant').json()['messages'][-1]
    assert reloaded['error'] == reply['error']
    assert reloaded['errorCode'] == 'agent_cli_output_invalid'


@pytest.mark.parametrize('engine,event', [
    ('claude', {'type': 'assistant', 'error': 'authentication_failed', 'message': {'content': []}}),
    ('codex', {'type': 'turn.failed', 'error': {'codexErrorInfo': 'unauthorized'}}),
])
def test_a_rejected_login_is_stored_with_its_cause(tmp_path, monkeypatch, engine, event):
    configs = ModelConfigs(tmp_path)
    for runtime, kinds in [('claude', ['agent']), ('codex', ['agent', 'image'])]:
        configs.save_harness_capabilities(runtime, kinds)
        for kind in kinds:
            _, revision = configs.harness_for_verification(runtime, kind)
            configs.mark_harness_verified(runtime, kind, revision, 'proof')
    script = f"import sys\nsys.stdin.read()\nprint({json.dumps(event)!r})"
    path, client, events = broken_cli_turn(tmp_path, monkeypatch, script, runtime=engine)
    remaining = ModelConfigs(tmp_path).harness_sources()
    expected = {('harness://codex', 'agent'), ('harness://codex', 'image'), ('harness://claude', 'agent')}
    assert {(item['url'], item['kind']) for item in remaining} == {row for row in expected if row[0] != f'harness://{engine}'}
    reply = events[-1]['conversation']['messages'][-1]
    assert reply['errorCode'] == 'agent_cli_login', reply
    assert reply['text'] == ''
    reloaded = client.get(path + '/assistant').json()['messages'][-1]
    assert reloaded['errorCode'] == 'agent_cli_login'
    assert reloaded['error'] == reply['error']


def test_reported_model_comes_from_each_cli_public_stream():
    assert native.reported_model('claude', {'type': 'system', 'subtype': 'init', 'model': 'claude-sonnet-5-5'}) == 'claude-sonnet-5-5'
    assert native.reported_model('claude', {'type': 'assistant', 'model': 'x'}) is None
    assert native.reported_model('antigravity', {'event': 'init', 'init': {'model': 'gemini-4-neon-high'}}) is None
    session = {'jsonrpc': '2.0', 'id': 2, 'result': {'sessionId': 's', 'configOptions': [
        {'id': 'reasoning_effort', 'currentValue': 'high'},
        {'id': 'model', 'currentValue': '["deepseek-account","deepseek-flash"]', 'options': [
            {'group': 'deepseek-official', 'options': [{'value': '["deepseek-official","deepseek-flash"]', 'name': 'Official Flash'}]},
            {'group': 'deepseek-account', 'options': [{'value': '["deepseek-account","deepseek-flash"]', 'name': 'DeepSeek-V4.1-Flash'}]}]}]}}
    assert native.reported_model('deepseek', session) == 'DeepSeek-V4.1-Flash'
    session['result']['configOptions'][1]['currentValue'] = '["gone","model"]'
    assert native.reported_model('deepseek', session) is None
    assert native.reported_model('deepseek', {'jsonrpc': '2.0', 'id': 1, 'result': {'protocolVersion': 1}}) is None
    assert native.reported_model('codex', {'type': 'thread.started', 'thread_id': 't'}) is None


CLAUDE_REPORTING_CLI = '''import json, sys
sys.stdin.read()
print(json.dumps({'type':'system','subtype':'init','session_id':'reported','model':'claude-reported'}))
print(json.dumps({'type':'system','subtype':'init','session_id':'reported','model':'claude-later'}))
print(json.dumps({'type':'assistant','session_id':'reported','message':{'content':[{'type':'text','text':'done'}]}}))
'''


@pytest.mark.parametrize('runtime_model, stored', [(None, 'claude-reported'), ('sonnet', None)])
def test_a_cli_default_turn_keeps_the_model_the_cli_reported(tmp_path, monkeypatch, runtime_model, stored):
    path, client, events = broken_cli_turn(tmp_path, monkeypatch, CLAUDE_REPORTING_CLI, 'claude', runtime_model)
    assert events[-1]['error'] is None, events
    assert all(event['type'] != 'model' for event in events)
    reply = client.get(path + '/assistant').json()['messages'][-1]
    assert reply['modelIsCliDefault'] is (runtime_model is None)
    assert reply.get('reportedModel') == stored


@pytest.mark.parametrize('outcome', ['timeout', 'nonzero', 'success'])
def test_windows_stop_parent_exits_during_taskkill(monkeypatch, outcome):
    from opendirector.agent import process

    async def blocked_pipe():
        await asyncio.Event().wait()

    child = SimpleNamespace(pid=123, returncode=None, wait=blocked_pipe)
    signals = []

    def signal_tree(target, *, force):
        signals.append(force)
        target.returncode = 0
        if outcome == 'timeout':
            raise subprocess.TimeoutExpired('taskkill', 0.25)
        if outcome == 'nonzero':
            raise subprocess.CalledProcessError(1, 'taskkill')

    monkeypatch.setattr(process, 'WINDOWS', True)
    monkeypatch.setattr(process, '_signal_tree', signal_tree)
    if outcome == 'success':
        asyncio.run(process.terminate(child, group=True))
    else:
        with pytest.raises(process.ProcessCleanupError) as error:
            asyncio.run(process.terminate(child, group=True))
        assert error.value.code == 'agent_cli_cleanup_failed'
    assert signals == [False]


def test_native_stop_drains_full_queue_and_releases_blocked_producers():
    async def run():
        queue = native._RunQueue(128)
        for item in range(128):
            await queue.put(item)
        producers = [asyncio.create_task(queue.put(item)) for item in range(150)]
        await asyncio.sleep(0)
        assert not any(task.done() for task in producers)
        queue.close()
        await asyncio.wait_for(asyncio.gather(*producers), 1)
        assert queue.empty()
    asyncio.run(run())


def test_media_launch_failure_stops_only_that_tool_for_the_turn(tmp_path):
    from opendirector.agent.windows_media import run_tool

    calls = []

    def launch(args):
        calls.append(args)
        return 0xc0000142 if args[0] == 'broken' else 1

    marker = tmp_path / 'ffmpeg.failed'
    assert run_tool('broken', ['-version'], marker, launch) == 126
    assert run_tool('broken', ['-version'], marker, launch) == 126
    assert len(calls) == 1
    for _ in range(2):
        assert run_tool('healthy', ['two words'], tmp_path / 'ffprobe.failed', launch) == 1
    assert len(calls) == 3
    assert calls[-1] == ['healthy', 'two words']


@pytest.mark.skipif(os.name != 'nt', reason='Windows media launcher')
def test_windows_media_launcher_preserves_arguments_and_exit_status(tmp_path):
    from opendirector.agent.windows_media import configure

    import shutil

    env = dict(os.environ)
    configure(tmp_path, env)
    for tool in ('ffmpeg', 'ffprobe'):
        launcher = tmp_path / (tool + '.exe')
        if not shutil.which(tool + '.exe'):
            continue
        assert launcher.is_file()
        result = subprocess.run([launcher, '-version'], env=env, capture_output=True, timeout=15)
        assert result.returncode == 0 and tool.encode() in result.stdout


@pytest.mark.skipif(os.name != 'nt', reason='Windows media launcher')
def test_codex_media_launchers_inherit_work_directory_access_and_expire(tmp_path):
    from opendirector.agent.windows_media import turn_launchers

    env = native.codex_environment()
    with turn_launchers(tmp_path, env) as directory:
        assert directory.parent == tmp_path
        assert Path(env['PATH'].split(os.pathsep)[0]) == directory
        (directory / 'ffmpeg.failed').write_text('0xc0000142', encoding='utf-8')
    assert not directory.exists()
    with turn_launchers(tmp_path, native.codex_environment()) as next_directory:
        assert next_directory != directory
        assert not (next_directory / 'ffmpeg.failed').exists()


@pytest.mark.skipif(os.name != 'nt', reason='Windows media launcher')
def test_concurrent_media_launchers_share_one_failed_start(tmp_path):
    from opendirector.agent.windows_media import turn_launchers

    calls = tmp_path / 'starts'
    python_cli(tmp_path / 'ffmpeg', """
import ctypes, os, time
with open(os.environ['MEDIA_CALLS'], 'a') as calls:
    calls.write('started\\n')
time.sleep(0.6)
ctypes.windll.kernel32.ExitProcess(0xc0000142)
""")
    env = dict(os.environ, MEDIA_CALLS=str(calls), PATH=str(tmp_path) + os.pathsep + os.environ['PATH'])
    with turn_launchers(tmp_path, env) as directory:
        def invoke():
            return subprocess.run([directory / 'ffmpeg.exe', '-version'], env=env, capture_output=True, timeout=20)

        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(invoke) for _ in range(2)]
        for result in results:
            assert result.result().returncode == 126
            assert b'0xc0000142' in result.result().stderr
        assert calls.read_text().splitlines() == ['started']

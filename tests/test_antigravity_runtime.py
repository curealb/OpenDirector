import asyncio
from contextlib import aclosing
import json
from pathlib import Path
from uuid import uuid4

import pytest
from process_helpers import python_cli

from opendirector.agent import antigravity
from opendirector.agent.catalog import model_choices
from opendirector.agent.context import RunContext
from opendirector.agent.runtime import AgentRuntimes, runtime_readiness, runtime_spec
from opendirector.domain.projects import ProjectError


MODELS = 'Fetching available models...\nacme-fast-low\tAcme Fast (Low)\nacme-pro-high\tAcme Pro (High)\n'

FAKE = r'''import json, os, sys
from pathlib import Path
mode = os.environ.get('AGY_TEST', 'success')
args = sys.argv[1:]
if args == ['--version']:
    print('1.5.18')
    raise SystemExit(0 if mode != 'broken' else 1)
if args == ['models']:
    if mode == 'logged_out':
        print('error: authentication required', file=sys.stderr)
        raise SystemExit(1)
    if mode == 'no_catalog':
        raise SystemExit(1)
    if mode == 'no_models':
        print('Fetching available models...')
        raise SystemExit(0)
    print(os.environ['AGY_MODELS'], end='')
    raise SystemExit(0)
stdin = sys.stdin.read()
Path(os.environ['AGY_RECORD']).write_text(json.dumps({'argv': args, 'stdin': stdin, 'cwd': os.getcwd()}))
session = args[args.index('--conversation') + 1] if '--conversation' in args else 'agy-conversation-1'
store = Path.home() / '.gemini/antigravity-cli/conversations'
store.mkdir(parents=True, exist_ok=True)
(store / f'{session}.db').write_text('')
def emit(value):
    print(json.dumps(value), flush=True)
def step(index, kind, state, **extra):
    emit({'event': 'step_update', 'step_update': {'conversation_id': session, 'step_index': index,
          'state': state, 'step_type': kind, **extra}})
def result(status='SUCCESS', response='', **extra):
    emit({'event': 'result', 'result': {'conversation_id': session, 'status': status, 'response': response,
          'num_turns': 1, **extra}})
emit({'event': 'init', 'conversation_id': session, 'init': {'cwd': os.getcwd(), 'tools': ['run_command'],
      'permission_mode': 'request-review'}})
step(0, 'user_input', 'DONE')
if mode == 'auth':
    result('ERROR', error='authentication required')
    raise SystemExit(1)
if mode == 'error':
    result('CANCELED', error='turn canceled')
    raise SystemExit(1)
if mode == 'denied':
    step(1, 'tool', 'ERROR', tool_name='run_command', tool_info={'name': 'run_command',
         'parameters': {'CommandLine': 'curl example.com'}, 'error': {'type': 'TOOL_ERROR', 'message': 'denied'}})
    result(denied_actions=[{'action': 'command', 'display_name': 'Bash'}])
    raise SystemExit(0)
if mode == 'empty':
    result()
    raise SystemExit(0)
if mode == 'silent':
    result(response='Only the result carries text.')
    raise SystemExit(0)
step(1, 'agent_response', 'ACTIVE', text_delta='Checking ')
step(1, 'agent_response', 'DONE', text_delta='the project.')
step(2, 'tool', 'ACTIVE', tool_name='run_command', tool_info={'name': 'run_command', 'parameters': {'CommandLine': 'opendirector project show'}})
step(2, 'tool', 'DONE', tool_name='run_command', tool_info={'name': 'run_command', 'parameters': {'CommandLine': 'opendirector project show'}, 'output': '{}'})
step(3, 'agent_response', 'ACTIVE', text_delta='It has ')
step(3, 'agent_response', 'DONE', text_delta='two nodes.')
if mode != 'incomplete':
    result(response={'longer': 'It has two nodes. Done.', 'revised': 'The project has three nodes.'}.get(mode, 'It has two nodes.'))
'''


@pytest.fixture
def cli(tmp_path, monkeypatch):
    binary = python_cli(tmp_path / 'agy', FAKE)
    monkeypatch.setattr('opendirector.agent.native.executable', lambda _: str(binary))
    monkeypatch.setattr('opendirector.agent.catalog.executable', lambda _: str(binary))
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('USERPROFILE', str(home))
    record = tmp_path / 'record.json'
    monkeypatch.setenv('AGY_RECORD', str(record))
    monkeypatch.setenv('AGY_MODELS', MODELS)
    return record


def run(tmp_path, *, messages=None, selected=(), conversation=None, model='acme-fast-low', thinking='auto'):
    return RunContext(runtime='antigravity', project_id=uuid4(), turn_id=uuid4(), session='test',
        conversation_id=conversation or uuid4(), directory=tmp_path / 'project', config=None,
        messages=messages or [{'role': 'user', 'content': 'Make a video'}],
        runtime_model=model, thinking=thinking, selected_skills=list(selected), skills=[])


def collect(context):
    async def consume():
        events = []
        async with aclosing(AgentRuntimes(None, None, None).stream(context)) as stream:
            async for event in stream:
                events.append(event)
        return events
    return asyncio.run(consume())


def body(events):
    text = ''
    for event in events:
        if event['type'] == 'delta':
            text += event['text']
        elif event['type'] == 'replace':
            text = event['text']
    return text


def test_parse_models_skips_progress_line():
    rows = antigravity.parse_models(MODELS)
    assert [(row['id'], row['label']) for row in rows] == [
        ('acme-fast-low', 'Acme Fast (Low)'), ('acme-pro-high', 'Acme Pro (High)')]
    assert all(row['efforts'] == [] for row in rows)


def test_parse_models_keeps_xhigh_and_orchestrator_without_efforts():
    output = (
        'Fetching available models...\n'
        'gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\n'
        'gemini-pro-orchestrator\tGemini Pro Orchestrator\n'
    )
    assert antigravity.parse_models(output) == [
        {'id': 'gemini-4-neon-xhigh', 'label': 'Gemini 4 Neon (XHigh)', 'efforts': []},
        {'id': 'gemini-pro-orchestrator', 'label': 'Gemini Pro Orchestrator', 'efforts': []},
    ]


@pytest.mark.parametrize(('mode', 'expected'), [
    ('success', ['acme-fast-low', 'acme-pro-high']),
    ('no_models', []),
])
def test_catalog_lists_models(cli, monkeypatch, mode, expected):
    monkeypatch.setenv('AGY_TEST', mode)
    assert [row['id'] for row in asyncio.run(model_choices('antigravity'))] == expected


@pytest.mark.parametrize(('mode', 'status', 'code'), [
    ('no_catalog', 503, 'antigravity_models'),
    ('logged_out', 401, 'antigravity_login'),
])
def test_catalog_failure_is_reported(cli, monkeypatch, mode, status, code):
    monkeypatch.setenv('AGY_TEST', mode)
    with pytest.raises(ProjectError) as error:
        asyncio.run(model_choices('antigravity'))
    assert (error.value.status, error.value.code) == (status, code)


@pytest.mark.parametrize(('mode', 'expected'), [
    ('success', 'ready'),
    ('logged_out', 'needs_login'),
    ('no_models', 'needs_configuration'),
    ('no_catalog', 'unknown'),
    ('broken', 'unknown'),
])
def test_readiness_probes_version_and_catalog(cli, monkeypatch, mode, expected):
    monkeypatch.setenv('AGY_TEST', mode)
    assert asyncio.run(runtime_readiness('antigravity')) == expected


def test_missing_install(monkeypatch):
    monkeypatch.setattr('opendirector.agent.native.executable', lambda _: None)
    assert asyncio.run(runtime_readiness('antigravity')) == 'not_installed'


def test_runtime_spec_is_a_native_skill_harness():
    spec = runtime_spec('antigravity')
    assert (spec.label, spec.group, spec.modelSource, spec.modelOverride) == ('Antigravity', 'harness', 'cli', True)
    assert spec.supportsSkills


def test_discovery_checks_the_installer_bin(tmp_path):
    from opendirector.agent.cli_discovery import common_candidates
    candidates = list(common_candidates('agy', tmp_path, 'darwin', {}))
    assert candidates[0] == tmp_path / '.gemini/bin/agy'


def test_turn_sends_stream_json_and_reconciles_result(cli, tmp_path):
    events = collect(run(tmp_path))
    assert body(events) == 'Checking the project.\n\nIt has two nodes.'
    record = json.loads(cli.read_text())
    argv = record['argv']
    assert argv[argv.index('--input-format') + 1] == 'stream-json'
    assert argv[argv.index('--output-format') + 1] == 'stream-json'
    assert '--disable-slash-commands' in argv and '-p=' in argv
    assert '--dangerously-skip-permissions' not in argv
    assert argv[argv.index('--model') + 1] == 'acme-fast-low'
    assert '--conversation' not in argv
    policy = json.loads(argv[argv.index('--settings') + 1])
    assert (policy['agentMode'], policy['enableTerminalSandbox'], policy['toolPermission']) == (
        '', True, 'proceed-in-sandbox')
    permissions = policy['permissions']
    assert permissions['allow'] == ['command(opendirector)', 'read_file(*)', f'write_file({record["cwd"]}/)']
    assert 'execute_url(*)' in permissions['deny']
    lines = record['stdin'].splitlines()
    assert len(lines) == 1
    message = json.loads(lines[0])
    assert message['event'] == 'user'
    prompt = message['message']['content']
    assert 'opendirector --operation-id <UUID> editor create --file payload.json' in prompt
    assert 'valid UUID' in prompt
    assert "'payload.document@motion.data.inputs.[]'" in prompt
    assert 'read_file' in prompt and 'view_file' not in prompt
    assert 'Make a video' in prompt
    trace = next(tmp_path.rglob('*.antigravity.jsonl')).read_text()
    assert 'opendirector project show' in trace


@pytest.mark.parametrize(('model', 'thinking'), [
    ('acme-fast-low', 'high'),
    ('gemini-4-neon-high', 'high'),
    ('gemini-4-neon-xhigh', 'low'),
    ('gemini-pro-orchestrator', 'low'),
])
def test_turn_omits_effort_flag_for_concrete_models(cli, tmp_path, model, thinking):
    collect(run(tmp_path, model=model, thinking=thinking))
    argv = json.loads(cli.read_text())['argv']
    assert argv[argv.index('--model') + 1] == model
    assert '--effort' not in argv
    assert not any(arg.startswith('--effort=') for arg in argv)


@pytest.mark.parametrize(('mode', 'expected'), [
    ('longer', 'Checking the project.\n\nIt has two nodes. Done.'),
    ('silent', 'Only the result carries text.'),
])
def test_result_fills_text_the_stream_did_not_show(cli, tmp_path, monkeypatch, mode, expected):
    monkeypatch.setenv('AGY_TEST', mode)
    assert body(collect(run(tmp_path))) == expected


def test_a_revised_final_response_replaces_the_streamed_draft(cli, tmp_path, monkeypatch):
    monkeypatch.setenv('AGY_TEST', 'revised')
    events = collect(run(tmp_path))
    streamed = ''.join(event['text'] for event in events if event['type'] == 'delta')
    assert streamed == 'Checking the project.\n\nIt has two nodes.'
    assert [event for event in events if event['type'] == 'replace'] == [
        {'type': 'replace', 'text': 'The project has three nodes.'}]
    assert body(events) == 'The project has three nodes.'


@pytest.mark.parametrize(('mode', 'status', 'code'), [
    ('auth', 401, 'antigravity_login'),
    ('error', 502, 'antigravity_failed'),
    ('denied', 502, 'antigravity_denied'),
    ('empty', 502, 'antigravity_empty'),
])
def test_failed_or_empty_results_fail_the_turn(cli, tmp_path, monkeypatch, mode, status, code):
    monkeypatch.setenv('AGY_TEST', mode)
    with pytest.raises(ProjectError) as error:
        collect(run(tmp_path))
    assert (error.value.status, error.value.code) == (status, code)
    if mode == 'denied':
        assert 'command（Bash）' in str(error.value)


def test_skill_instruction_reaches_the_cli(cli, tmp_path):
    collect(run(tmp_path, selected=['example']))
    prompt = json.loads(json.loads(cli.read_text())['stdin'])['message']['content']
    assert '.agents/skills/example/SKILL.md' in prompt


def follow_up(tmp_path, conversation):
    return run(tmp_path, conversation=conversation, messages=[{'role': 'user', 'content': 'Make a video'},
        {'role': 'assistant', 'content': 'It has two nodes.'}, {'role': 'user', 'content': 'And a title'}])


def test_resume_keeps_the_workspace_and_skips_history(cli, tmp_path):
    conversation = uuid4()
    collect(run(tmp_path, conversation=conversation))
    work = json.loads(cli.read_text())['cwd']
    collect(follow_up(tmp_path, conversation))
    record = json.loads(cli.read_text())
    assert record['argv'][record['argv'].index('--conversation') + 1] == 'agy-conversation-1'
    assert record['cwd'] == work
    prompt = json.loads(record['stdin'])['message']['content']
    assert 'Make a video' not in prompt and 'And a title' in prompt
    assert 'read_file' not in prompt and 'opendirector --operation-id' not in prompt


def test_missing_completion_does_not_save_a_resumable_session(cli, tmp_path, monkeypatch):
    monkeypatch.setenv('AGY_TEST', 'incomplete')
    context = run(tmp_path)
    assert body(collect(context)) == 'Checking the project.\n\nIt has two nodes.'
    assert not (context.native_session_path() / 'session.json').exists()
    collect(follow_up(tmp_path, context.conversation_id))
    record = json.loads(cli.read_text())
    assert '--conversation' not in record['argv']
    prompt = json.loads(record['stdin'])['message']['content']
    assert 'Make a video' in prompt and 'And a title' in prompt


def test_missing_native_conversation_replays_the_history(cli, tmp_path):
    conversation = uuid4()
    collect(run(tmp_path, conversation=conversation))
    work = json.loads(cli.read_text())['cwd']
    (Path.home() / '.gemini/antigravity-cli/conversations/agy-conversation-1.db').unlink()
    collect(follow_up(tmp_path, conversation))
    record = json.loads(cli.read_text())
    assert '--conversation' not in record['argv']
    assert record['cwd'] == work
    prompt = json.loads(record['stdin'])['message']['content']
    assert 'Make a video' in prompt and 'And a title' in prompt
    assert 'read_file' in prompt and 'view_file' not in prompt


def test_antigravity_error_codes_have_english_localization():
    from opendirector_api.localization import localized_error_for_language

    for code, status in (
        ('antigravity_login', 401),
        ('antigravity_models', 503),
        ('antigravity_failed', 502),
        ('antigravity_denied', 502),
        ('antigravity_empty', 502),
    ):
        chinese = '中文错误'
        assert localized_error_for_language('zh-CN', chinese=chinese, status=status, code=code) == chinese
        english = localized_error_for_language('en-US', chinese=chinese, status=status, code=code)
        assert 'Antigravity' in english and chinese not in english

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
def tool(index, name, state, parameters, **info):
    step(index, 'tool', state, tool_name=name, tool_info={'name': name, 'parameters': parameters, **info})
DENIED = {'type': 'TOOL_ERROR', 'message': 'permission check failed for unsandboxed "curl example.com": user denied permission to run command'}
if mode in {'denied', 'partial_denied'}:
    tool(1, 'run_command', 'ACTIVE', {'CommandLine': 'curl example.com'})
    tool(1, 'run_command', 'ERROR', {'CommandLine': 'curl example.com'}, error=DENIED)
    actions = [{'action': 'command', 'display_name': 'Bash'}]
    if mode == 'partial_denied':
        actions.append({'action': 'download_url', 'display_name': 'Download'})
    result(response='Done without the download.' if mode == 'partial_denied' else '', denied_actions=actions)
    raise SystemExit(0)
if mode == 'empty':
    tool(1, 'read_file', 'ACTIVE', {'Path': 'brief.md'})
    tool(1, 'read_file', 'DONE', {'Path': 'brief.md'}, output='# Brief')
    result()
    raise SystemExit(0)
if mode == 'tools':
    tool(1, 'update_steps', 'ACTIVE', {'steps': [{'title': 'Read'}]})
    tool(1, 'update_steps', 'DONE', {'steps': [{'title': 'Read'}]})
    tool(2, 'read_file', 'ACTIVE', {'Path': 'brief.md', 'StartLine': 1, 'EndLine': 20})
    tool(2, 'read_file', 'DONE', {'Path': 'brief.md', 'StartLine': 1, 'EndLine': 20}, output='# Brief')
    tool(3, 'write_file', 'ACTIVE', {'Path': 'shot.md', 'CodeContent': 'secret draft'})
    tool(3, 'write_file', 'DONE', {'Path': 'shot.md', 'CodeContent': 'secret draft'})
    tool(4, 'run_command', 'ACTIVE', {'CommandLine': 'ls', 'Cwd': '/private/work'})
    tool(4, 'run_command', 'DONE', {'CommandLine': 'ls', 'Cwd': '/private/work'},
         output='Duration: 2s\nCommand exited with code 0.\n\nCommand output:\n' + 'x' * 70000)
    tool(5, 'read_file', 'ACTIVE', {'Path': 'missing.md'})
    tool(5, 'read_file', 'ERROR', {'Path': 'missing.md'}, error={'type': 'TOOL_ERROR', 'message': 'file does not exist'})
    result(response='Read and wrote the files.')
    raise SystemExit(0)
if mode == 'exit':
    tool(1, 'run_command', 'ACTIVE', {'CommandLine': 'ls missing'})
    tool(1, 'run_command', 'DONE', {'CommandLine': 'ls missing'},
         output='Command exited with code 1.\n\nCommand output:\nls: missing: No such file or directory\n')
    tool(2, 'run_command', 'ACTIVE', {'CommandLine': 'opendirector canvas text create --operation-id x'})
    tool(2, 'run_command', 'DONE', {'CommandLine': 'opendirector canvas text create --operation-id x'},
         output='Command exited with code 2.\n\nCommand output:\nNo such option: --operation-id\n')
    result(response='The command failed.')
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


def collect_partial(context):
    events = []

    async def consume():
        async with aclosing(AgentRuntimes(None, None, None).stream(context)) as stream:
            async for event in stream:
                events.append(event)
    try:
        asyncio.run(consume())
    except ProjectError as error:
        return events, error
    return events, None


def tools(events):
    rows = {}
    for event in events:
        if event['type'] == 'tool':
            rows[event['id']] = event
    return list(rows.values())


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


def test_native_tool_steps_become_tool_rows_with_allowed_arguments(cli, tmp_path, monkeypatch):
    monkeypatch.setenv('AGY_TEST', 'tools')
    events = collect(run(tmp_path))
    rows = tools(events)
    assert [row['name'] for row in rows] == ['read_file', 'write_file', 'run_command', 'read_file']
    assert [row['id'] for row in rows] == [f'antigravity:agy-conversation-1:{index}' for index in (2, 3, 4, 5)]
    assert [row['status'] for row in rows] == ['complete', 'complete', 'complete', 'failed']
    assert rows[0]['arguments'] == {'Path': 'brief.md', 'StartLine': 1, 'EndLine': 20}
    assert rows[1]['arguments'] == {'Path': 'shot.md'}
    assert 'secret draft' not in json.dumps(events)
    assert rows[2]['arguments'] == {'CommandLine': 'ls'}
    assert len(rows[2]['result']) == 65536 and rows[2]['resultTruncated'] is True
    assert rows[3]['error'] == 'file does not exist'
    running = [event for event in events if event['type'] == 'tool' and event['status'] == 'running']
    assert len(running) == 4
    assert body(events) == 'Read and wrote the files.'


def test_nonzero_exit_fails_the_step_even_when_agy_reports_done(cli, tmp_path, monkeypatch):
    monkeypatch.setenv('AGY_TEST', 'exit')
    rows = tools(collect(run(tmp_path)))
    assert [(row['status'], row['error']) for row in rows] == [
        ('failed', 'Command exited with code 1: ls: missing: No such file or directory'),
        ('failed', 'Command exited with code 2: No such option: --operation-id'),
    ]


def test_opendirector_step_without_a_bridge_call_stays_visible(cli, tmp_path):
    rows = tools(collect(run(tmp_path)))
    assert [(row['name'], row['status'], row['arguments']) for row in rows] == [
        ('run_command', 'complete', {'CommandLine': 'opendirector project show'})]


def test_opendirector_step_seen_by_the_bridge_is_not_shown_twice():
    state = {}
    command = {'name': 'run_command', 'parameters': {'CommandLine': 'opendirector project show'}}

    def native(index, phase, **info):
        return antigravity.events({'event': 'step_update', 'step_update': {
            'conversation_id': 'c', 'step_index': index, 'state': phase, 'step_type': 'tool',
            'tool_info': {**command, **info}}}, state)

    assert native(2, 'ACTIVE') == []
    for status in ('running', 'complete'):
        antigravity.note_bridge({'type': 'tool', 'id': 'cli:1', 'status': status}, state)
    antigravity.note_bridge({'type': 'tool', 'id': 'cli:2', 'status': 'running'}, state)
    assert native(2, 'DONE', output='Command exited with code 0.') == []
    assert state['bridge'] == 2
    assert native(9, 'ACTIVE', callId='nine') == []
    assert native(10, 'ACTIVE', callId='ten') == []
    antigravity.note_bridge({'type': 'tool', 'id': 'cli:ten', 'status': 'running'}, state)
    assert native(10, 'DONE') == []
    assert native(9, 'DONE', output='Command exited with code 2.')[0]['status'] == 'failed'
    assert native(3, 'ACTIVE') == []
    assert [row['status'] for row in native(3, 'DONE', output='Command exited with code 2.')] == ['failed']
    assert native(4, 'ACTIVE') == []
    antigravity.note_bridge({'type': 'tool', 'id': 'cli:2', 'status': 'running'}, state)
    assert native(4, 'DONE', output='Command exited with code 0.') == []


def test_denied_steps_are_listed_before_the_empty_reply_fails(cli, tmp_path, monkeypatch):
    monkeypatch.setenv('AGY_TEST', 'denied')
    events, error = collect_partial(run(tmp_path))
    assert (error.status, error.code) == (502, 'antigravity_denied')
    rows = tools(events)
    assert len(rows) == 1
    assert rows[0]['status'] == 'failed' and rows[0]['code'] == 'antigravity_denied_action'
    assert rows[0]['arguments'] == {'CommandLine': 'curl example.com'}
    assert rows[0]['error'] == antigravity.DENIED_TEXT


def test_partly_denied_turn_keeps_the_reply_and_lists_each_denial(cli, tmp_path, monkeypatch):
    monkeypatch.setenv('AGY_TEST', 'partial_denied')
    events = collect(run(tmp_path))
    rows = tools(events)
    assert [(row['name'], row['code']) for row in rows] == [
        ('run_command', 'antigravity_denied_action'), ('download_url', 'antigravity_denied_action')]
    assert rows[1]['arguments'] == {'displayName': 'Download'}
    assert body(events) == 'Done without the download.'


def test_empty_reply_keeps_the_steps_it_already_took(cli, tmp_path, monkeypatch):
    monkeypatch.setenv('AGY_TEST', 'empty')
    events, error = collect_partial(run(tmp_path))
    assert error.code == 'antigravity_empty'
    assert [(row['name'], row['status']) for row in tools(events)] == [('read_file', 'complete')]


def test_native_rows_never_carry_the_bridge_token():
    from opendirector.agent.native import redacted

    token = 'tok-' + 'x' * 40
    state = {'redact': lambda text: redacted(text, {'apiKey': 'key-9'}, token)}
    output = 'a' * (antigravity.RESULT_LIMIT - 10) + token + ' key-9'
    [row] = antigravity.events({'event': 'step_update', 'step_update': {
        'conversation_id': 'c', 'step_index': 1, 'state': 'ERROR', 'step_type': 'tool',
        'tool_info': {'name': 'run_command', 'parameters': {'CommandLine': f'echo {token}'},
                      'output': output, 'error': {'message': f'bad {token} key-9'}}}}, state)
    assert 'tok-' not in json.dumps(row) and 'key-9' not in json.dumps(row)


RECORDED = Path(__file__).resolve().parents[2] / 'fixtures' / 'antigravity'


def replay(name):
    state, rows = {}, {}
    for line in (RECORDED / f'{name}.jsonl').read_text(encoding='utf-8').splitlines():
        record = json.loads(line)
        if 'native' in record:
            produced = antigravity.events(record['native'], state)
        else:
            antigravity.note_bridge(record, state)
            produced = [record]
        rows.update((event['id'], event) for event in produced if event['type'] == 'tool')
    return list(rows.values()), state.get('failure')


def test_recorded_success_shows_each_call_once():
    rows, failure = replay('success')
    assert failure is None
    assert [(row['name'], row['status']) for row in rows] == [
        ('run_command', 'complete'), ('run_command', 'complete'),
        ('opendirector project show', 'complete'), ('opendirector model list', 'complete'),
        ('read_file', 'complete'), ('write_file', 'complete'), ('write_file', 'complete'),
        *[('opendirector canvas text create', 'complete')] * 8]
    assert [row['arguments'] for row in rows[:2]] == [
        {'CommandLine': 'ls -la'}, {'CommandLine': 'opendirector capabilities'}]
    assert all(set(row['arguments']) <= {'Path', 'StartLine', 'EndLine'}
               for row in rows if row['name'] in ('read_file', 'write_file'))


def test_recorded_nonzero_exit_is_failed():
    [row], failure = replay('exit')
    assert failure is None
    assert row['status'] == 'failed'
    assert row['error'].startswith('Command exited with code 1: ls: /no/such/dir')


def test_recorded_denial_after_a_bridge_call_is_listed_once():
    rows, failure = replay('steps-then-denied')
    assert [(row['name'], row['status'], row.get('code')) for row in rows] == [
        ('opendirector project show', 'complete', None),
        ('run_command', 'failed', 'antigravity_denied_action')]
    assert rows[1]['arguments'] == {'CommandLine': 'curl -sI https://example.com'}
    assert failure.code == 'antigravity_denied'


def test_recorded_denied_empty_turn_keeps_the_denied_row():
    rows, failure = replay('denied-empty')
    assert [(row['name'], row.get('code')) for row in rows] == [('run_command', 'antigravity_denied_action')]
    assert failure.code == 'antigravity_denied'


def test_denied_action_names_are_redacted():
    state = {'redact': lambda text: text.replace('tok-1', '[redacted]')}
    rows = antigravity.events({'event': 'result', 'result': {
        'status': 'SUCCESS', 'response': 'done', 'conversation_id': 'c',
        'denied_actions': [{'action': 'command', 'display_name': 'curl tok-1'}]}}, state)
    assert 'tok-1' not in json.dumps(rows)

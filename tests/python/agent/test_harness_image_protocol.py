import asyncio
from base64 import b64encode
from binascii import crc32
from io import BytesIO
import json
from pathlib import Path
import sys

from PIL import Image
import pytest

from opendirector.agent import harness_generation as harness
from opendirector.domain.generation import GenerationError
from opendirector.domain.projects import ProjectError


pytestmark = pytest.mark.cpu
CONFIG = {'url': 'harness://codex', 'kind': 'image', 'harnessModelId': 'fixture-model',
          'inputModalities': ['text', 'image']}
APP_SERVER = """
import json
from pathlib import Path
import sys
import time

scenario, result_path, trace, command = sys.argv[1:]
assert command == 'app-server'

def read():
    return json.loads(sys.stdin.readline())

def send(**message):
    print(json.dumps(message), flush=True)

initialize = read()
assert initialize['method'] == 'initialize'
assert initialize['params']['capabilities'] == {'experimentalApi': True}
if scenario == 'initialize-timeout':
    time.sleep(30)
send(id=initialize['id'], result={})
assert read() == {'method': 'initialized'}
start = read()
assert start['method'] == 'thread/start'
assert start['params']['model'] == 'fixture-model'
assert Path(start['params']['cwd']).resolve() == Path.cwd()
assert not list(Path.cwd().glob('reference-*'))
assert start['params']['ephemeral'] is True
assert start['params']['sandbox'] == 'read-only'
assert start['params']['approvalPolicy'] == 'never'
resolved = 'new-model' if scenario in ('lost-input', 'new-vision', 'model-replaced') else 'fixture-model'
send(id=start['id'], result={'thread': {'id': 'fixture-thread'}, 'model': resolved})
turn = read()
assert turn['method'] == 'turn/start'
assert turn['params']['threadId'] == 'fixture-thread'
text, image = turn['params']['input']
assert text == {'type': 'text', 'text': 'Rain on the final tram', 'text_elements': []}
assert image['type'] == 'localImage'
reference = Path(image['path'])
assert reference.resolve().parent == Path.cwd().parent / 'references'
assert reference.read_bytes().startswith(b'\\x89PNG')
if scenario.startswith('text-'):
    assert turn['params']['effort'] == 'low'
    assert 'approximately 18 tokens' in start['params']['developerInstructions']
    Path(trace).write_text(str(reference))
    if scenario not in ('text-before-reply', 'text-dropped-reply'):
        send(id=turn['id'], result={'turn': {'id': 'fixture-turn'}})
    send(method='item/completed', params={'threadId': 'fixture-thread', 'turnId': 'fixture-turn',
        'item': {'type': 'agentMessage', 'phase': 'commentary', 'text': 'I will examine the tram.'}})
    if scenario != 'text-dropped-reply':
        send(method='item/completed', params={'threadId': 'fixture-thread', 'turnId': 'other-turn',
            'item': {'type': 'agentMessage', 'phase': 'final_answer', 'text': 'An unrelated result.'}})
    if scenario == 'text-disconnected':
        sys.exit()
    send(method='item/completed', params={'threadId': 'fixture-thread', 'turnId': 'fixture-turn',
        'item': {'type': 'agentMessage', 'phase': 'final_answer', 'text': 'The tram leaves in the rain.'}})
    send(method='turn/completed', params={'threadId': 'fixture-thread', 'turn': {
        'id': 'fixture-turn', 'status': 'completed'}})
    if scenario == 'text-before-reply':
        send(id=turn['id'], result={'turn': {'id': 'fixture-turn'}})
    sys.exit()
if scenario in ('failed-turn-no-ack', 'bad-request-no-ack'):
    reason = 'badRequest' if scenario == 'bad-request-no-ack' else 'unauthorized'
    send(method='turn/completed', params={'threadId': 'fixture-thread', 'turn': {
        'id': 'fixture-turn', 'status': 'failed', 'error': {'codexErrorInfo': reason}}})
    sys.exit()
if scenario.endswith(('-before-ack', '-no-ack')):
    if scenario == 'auth-started-no-ack':
        send(method='turn/started', params={'threadId': 'fixture-thread', 'turn': {'id': 'fixture-turn'}})
    send(method='error', params={
        'threadId': 'other' if scenario == 'other-thread-no-ack' else 'fixture-thread',
        'turnId': {'other-turn-before-ack': 'other', 'blank-turn-no-ack': ''}.get(scenario, 'fixture-turn'),
        'error': {'codexErrorInfo': 'usageLimitExceeded' if scenario.startswith('quota-') else 'unauthorized'},
        'willRetry': scenario == 'retry-no-ack'})
    if scenario in ('timeout-no-ack', 'auth-started-no-ack'):
        time.sleep(30)
    if scenario.endswith('-no-ack'):
        sys.exit()
if scenario.startswith('image-before-reply'):
    item = {'type': 'imageGeneration', 'status': 'completed', **json.loads(Path(result_path).read_bytes())}
    early_turn = 'other-turn' if scenario.endswith('other-turn') else 'fixture-turn'
    if scenario == 'image-before-reply-ambiguous':
        send(method='turn/started', params={'threadId': 'fixture-thread', 'turn': {'id': 'competing-turn'}})
    send(method='item/completed', params={'threadId': 'fixture-thread', 'turnId': early_turn, 'item': item})
    if scenario != 'image-before-reply-incomplete':
        send(method='turn/completed', params={'threadId': 'fixture-thread', 'turn': {'id': early_turn, 'status': 'completed'}})
    if scenario in ('image-before-reply', 'image-before-reply-other-turn'):
        send(id=turn['id'], result={'turn': {'id': 'fixture-turn'}})
    Path(trace).write_text(str(reference))
    sys.exit()
send(id=turn['id'], result={'turn': {'id': 'fixture-turn'}})
if scenario.endswith('-before-ack'):
    sys.exit()
send(id=91, method='item/commandExecution/requestApproval', params={'threadId': 'fixture-thread'})
approval = read()
assert approval['id'] == 91 and approval['error']['code'] == -32601
Path(trace).write_text(str(reference))
if scenario == 'truncated':
    sys.stdout.write('{')
    sys.exit(1)
if scenario in ('auth-disconnect', 'quota-disconnect'):
    send(method='error', params={'threadId': 'fixture-thread', 'turnId': 'fixture-turn',
         'error': {'codexErrorInfo': 'usageLimitExceeded' if scenario == 'quota-disconnect' else 'unauthorized'},
         'willRetry': False})
    sys.exit()
if scenario == 'disconnect':
    sys.exit()
if scenario == 'slow-image':
    time.sleep(0.3)
if scenario == 'timeout':
    time.sleep(30)
    sys.exit()

item = {'type': 'imageGeneration', 'status': 'completed', **json.loads(Path(result_path).read_bytes())}
if scenario in ('unauthorized', 'usageLimitExceeded', 'retry'):
    error = {'codexErrorInfo': scenario, 'message': 'private account details'}
    send(method='error', params={'threadId': 'fixture-thread', 'turnId': 'fixture-turn',
         'error': error, 'willRetry': scenario == 'retry'})
    if scenario != 'retry':
        send(method='turn/completed', params={'threadId': 'fixture-thread', 'turn': {
            'status': 'failed', 'error': error}})
        sys.exit()
if scenario == 'missing-tool':
    item = {'type': 'agentMessage'}
if scenario == 'invalid-event':
    print('[]', flush=True)
if scenario == 'invalid-item':
    item = None
send(method='item/completed', params={'threadId': 'another-thread', 'item': {
    'type': 'imageGeneration', 'status': 'completed', 'result': '%%%'}})
send(method='item/completed', params={'threadId': 'fixture-thread', 'item': item})
send(method='turn/completed', params={'threadId': 'fixture-thread', 'turn': {'status': 'completed'}})
"""


def image_bytes(format_='PNG', size=(4, 3)):
    output = BytesIO()
    Image.new('RGB', size, '#a64831').save(output, format_)
    return output.getvalue()


@pytest.mark.parametrize('scenario', ['text-after-reply', 'text-before-reply', 'text-dropped-reply', 'text-disconnected'])
def test_codex_text_with_reference_uses_the_session_turn(tmp_path, monkeypatch, scenario):
    script, trace = (tmp_path / name for name in ('app_server.py', 'reference.txt'))
    script.write_text(APP_SERVER, encoding='utf-8')
    monkeypatch.setattr(harness.native, 'codex_environment', lambda: {'CODEX_HOME': str(tmp_path)})
    monkeypatch.setattr(harness.prompt_rewrite, 'cli_args', lambda _runtime: [
        sys.executable, str(script), scenario, str(tmp_path / 'unused'), str(trace),
    ])
    dispatch_models, execution_models = [], []

    async def before_dispatch(*, reported_model):
        assert not trace.exists()
        dispatch_models.append(reported_model)

    parts = [{'type': 'text', 'text': 'Rain on the final tram'}, {
        'type': 'image_url', 'image_url': {'url': f'data:image/png;base64,{b64encode(image_bytes()).decode()}'},
    }]

    async def run():
        return await harness.generate({**CONFIG, 'kind': 'agent'}, parts, thinking='low', max_tokens=18,
                                      before_dispatch=before_dispatch, on_model=execution_models.append)

    if scenario == 'text-disconnected':
        with pytest.raises(GenerationError) as issue:
            asyncio.run(run())
        assert issue.value.details.category == 'submission_unknown'
    else:
        artifact = asyncio.run(run())
        assert artifact.suffix == 'md' and artifact.data == b'The tram leaves in the rain.'
    assert dispatch_models == execution_models == ['fixture-model']
    assert not Path(trace.read_text()).exists()


@pytest.mark.parametrize(('result_source', 'failure'), [
    ('base64', None),
    ('image-before-reply', None),
    ('image-before-reply-other-turn', 'harness_connection_lost'),
    ('image-before-reply-dropped', None),
    ('image-before-reply-incomplete', 'harness_connection_lost'),
    ('image-before-reply-ambiguous', 'harness_connection_lost'),
    ('saved-jpeg', None),
    ('webp', None),
    ('animated', None),
    ('retry', None),
    ('slow-image', None),
    ('unauthorized', 'harness_authentication'),
    ('auth-disconnect', 'harness_authentication'),
    ('quota-disconnect', 'harness_quota'),
    ('quota-no-ack', 'harness_quota'),
    ('quota-before-ack', 'harness_quota'),
    ('auth-before-ack', 'harness_authentication'),
    ('auth-no-ack', 'harness_authentication'),
    ('failed-turn-no-ack', 'harness_authentication'),
    ('bad-request-no-ack', 'harness_generation_failed'),
    ('timeout-no-ack', 'harness_authentication'),
    ('auth-started-no-ack', 'harness_authentication'),
    ('retry-no-ack', 'harness_connection_lost'),
    ('blank-turn-no-ack', 'harness_connection_lost'),
    ('other-thread-no-ack', 'harness_connection_lost'),
    ('other-turn-before-ack', 'harness_connection_lost'),
    ('lost-input', 'harness_reference_image_unsupported'),
    ('model-replaced', 'harness_model_unavailable'),
    ('new-vision', None),
    ('usageLimitExceeded', 'harness_quota'),
    ('missing-tool', 'harness_image_missing'),
    ('malformed', 'harness_image_invalid'),
    ('invalid-event', 'harness_connection_lost'),
    ('invalid-item', 'harness_connection_lost'),
    ('non-image', 'harness_image_invalid'),
    ('broken-pixels', 'harness_image_invalid'),
    ('oversize', 'harness_image_invalid'),
    ('disconnect', 'harness_connection_lost'),
    ('truncated', 'harness_connection_lost'),
    ('timeout', 'harness_timeout'),
    ('initialize-timeout', 'harness_request_failed'),
])
def test_codex_image_app_server_exchange(tmp_path, monkeypatch, result_source, failure):
    root = tmp_path.resolve() / 'generated_images'
    root.mkdir()
    png = image_bytes()
    result = {'result': b64encode(png).decode()}
    expected, suffix, frames = png, 'png', 1
    if result_source in ('webp', 'animated'):
        output = BytesIO()
        frames = 2 if result_source == 'animated' else 1
        Image.new('RGB', (4, 3), 'blue').save(output, 'WEBP', save_all=frames == 2,
            append_images=[Image.new('RGB', (4, 3), 'red')], duration=100)
        expected, suffix = output.getvalue(), 'webp'
        result = {'result': b64encode(expected).decode()}
    elif result_source == 'saved-jpeg':
        path = root / 'result.jpg'
        path.write_bytes(image_bytes('JPEG'))
        expected, suffix = path.read_bytes(), 'jpg'
        result = {'savedPath': str(path)}
    elif result_source == 'malformed':
        result = {'result': '%%%'}
    elif result_source == 'non-image':
        result = {'result': b64encode(b'plain text').decode()}
    elif result_source == 'broken-pixels':
        start = png.index(b'IDAT')
        end = start + 4 + int.from_bytes(png[start - 4:start], 'big')
        chunk = b'IDAT' + bytes(end - start - 4)
        damaged = png[:start] + chunk + crc32(chunk).to_bytes(4, 'big') + png[end + 4:]
        with Image.open(BytesIO(damaged)) as image:
            image.verify()
        result = {'result': b64encode(damaged).decode()}
    elif result_source == 'oversize':
        monkeypatch.setattr(harness, 'IMAGE_LIMIT', 2048)
        result = {'result': b64encode(b'x' * 2049).decode()}
    elif result_source == 'slow-image':
        monkeypatch.setattr(harness, 'HARNESS_TURN_TIMEOUT_SECONDS', 0.1)
    elif result_source in {'timeout', 'timeout-no-ack', 'initialize-timeout'}:
        monkeypatch.setattr(harness, 'IMAGE_TURN_TIMEOUT_SECONDS', 2)
    payload, script, trace = (tmp_path / name for name in ('result.json', 'app_server.py', 'approvals.txt'))
    payload.write_text(json.dumps(result), encoding='utf-8')
    script.write_text(APP_SERVER, encoding='utf-8')
    monkeypatch.setattr(harness.native, 'codex_environment', lambda: {'CODEX_HOME': str(tmp_path)})
    monkeypatch.setattr(harness.prompt_rewrite, 'cli_args', lambda _runtime: [
        sys.executable, str(script), result_source, str(payload), str(trace),
    ])
    parts = [{'type': 'text', 'text': 'Rain on the final tram'}, {
        'type': 'image_url', 'image_url': {'url': f'data:image/png;base64,{b64encode(png).decode()}'},
    }]
    if result_source in {'lost-input', 'new-vision'}:
        from opendirector.agent import catalog

        async def choices(runtime):
            inputs = ['text', 'image'] if result_source == 'new-vision' else ['text']
            return [{'id': 'new-model', 'inputModalities': inputs}]

        monkeypatch.setattr(catalog, 'model_choices', choices)
    config = {**CONFIG, 'harnessModelExplicit': result_source == 'model-replaced'}
    if failure:
        with pytest.raises(GenerationError) as issue:
            operation = harness.generate(config, parts)
            if result_source == 'auth-started-no-ack':
                operation = asyncio.wait_for(operation, timeout=4)
            asyncio.run(operation)
        assert issue.value.details.providerCode == failure
        assert 'private account' not in str(issue.value)
        if failure in ('harness_connection_lost', 'harness_timeout'):
            assert issue.value.details.category == 'submission_unknown' and issue.value.details.providerStatus is None
        if result_source in ('initialize-timeout', 'bad-request-no-ack'):
            assert issue.value.details.category == 'provider' and issue.value.details.providerStatus == 'failed'
        if failure in ('harness_authentication', 'harness_quota'):
            assert issue.value.details.category == ('quota' if failure == 'harness_quota' else 'authentication')
    else:
        artifact = asyncio.run(harness.generate(config, parts))
        assert artifact.suffix == suffix and artifact.data == expected
        with Image.open(BytesIO(artifact.data)) as image:
            assert getattr(image, 'n_frames', 1) == frames and image.size == (4, 3)
    if result_source in {'lost-input', 'model-replaced', 'initialize-timeout'} or result_source.endswith(('-before-ack', '-no-ack')):
        assert not trace.exists()
    else:
        assert trace.is_file()
        assert not Path(trace.read_text()).exists()


def test_image_result_rejects_unusable_items_and_large_dimensions(tmp_path):
    encoded = b64encode(image_bytes(size=(4001, 4000))).decode()
    assert harness._image_bytes({'status': 'succeeded', 'result': encoded}, tmp_path) is None
    assert harness._image_bytes({'status': 'failed', 'result': '%%%'}, tmp_path) is None
    assert harness._image_bytes({'status': 'completed', 'failure': 'failure', 'result': '%%%'}, tmp_path) is None
    assert harness._image_bytes({'status': 'completed'}, tmp_path) is None


def test_saved_image_limits_and_root(tmp_path, monkeypatch):
    workspace = tmp_path.resolve()
    root = workspace / 'generated_images'
    root.mkdir()
    outside = workspace / 'outside.png'
    outside.write_bytes(image_bytes())
    for path, error in ((outside, ValueError), (root / '..' / outside.name, ProjectError)):
        with pytest.raises(error):
            harness._image_bytes({'status': 'completed', 'savedPath': str(path)}, root)
    large = root / 'large.png'
    large.write_bytes(image_bytes())
    monkeypatch.setattr(harness, 'IMAGE_LIMIT', large.stat().st_size - 1)
    assert harness._image_bytes({'status': 'completed', 'savedPath': str(large)}, root) is None


@pytest.mark.parametrize(('engine', 'event', 'category'), [
    ('codex', {'type': 'turn.started'}, 'submission_unknown'),
    ('claude', {'type': 'assistant'}, 'submission_unknown'),
    ('claude', {'type': 'assistant', 'error': 'authentication_failed'}, 'authentication'),
    ('codex', {'type': 'turn.failed', 'error': {'codexErrorInfo': 'usageLimitExceeded'}}, 'quota'),
    ('codex', {'type': 'error', 'willRetry': False, 'error': {'codexErrorInfo': 'usageLimitExceeded'}}, 'quota'),
    ('codex', {'type': 'turn.failed', 'error': {'codexErrorInfo': 'unauthorized'}}, 'authentication'),
])
def test_text_turn_uses_structured_cli_error_without_leaking_output(tmp_path, monkeypatch, engine, event, category):
    script = tmp_path / 'text_cli.py'
    payload = json.dumps({**event, 'message': 'private CLI output'})
    script.write_text(f"import sys\nsys.stdin.read()\nprint({payload!r})\nsys.exit(1)\n")
    monkeypatch.setattr(harness.prompt_rewrite, 'cli_args', lambda runtime: [sys.executable, str(script)])
    with pytest.raises(GenerationError) as issue:
        asyncio.run(harness.generate({**CONFIG, 'kind': 'agent', 'url': f'harness://{engine}'}, 'Short script'))
    assert issue.value.details.category == category
    assert 'private CLI output' not in str(issue.value)


@pytest.mark.parametrize('runtime', ['codex', 'claude'])
def test_text_cli_startup_timeout_precedes_submission(monkeypatch, runtime):
    async def spawn(*args, **kwargs):
        await asyncio.sleep(30)

    monkeypatch.setattr(harness.prompt_rewrite, 'cli_args', lambda _: ['fixture-cli'])
    monkeypatch.setattr(harness.native, 'codex_isolation_flags', lambda _: ())
    monkeypatch.setattr(harness.prompt_rewrite.asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setattr(harness, 'HARNESS_TURN_TIMEOUT_SECONDS', 0.02)
    with pytest.raises(GenerationError) as issue:
        asyncio.run(harness.generate({**CONFIG, 'kind': 'agent', 'url': f'harness://{runtime}'}, 'Short script'))
    assert issue.value.details.providerCode == 'harness_request_failed'
    assert issue.value.details.providerStatus == 'failed'


@pytest.mark.parametrize('runtime', ['codex', 'claude'])
@pytest.mark.parametrize('exit_code', [0, 1])
def test_text_turn_without_a_terminal_event_has_unknown_submission(tmp_path, monkeypatch, runtime, exit_code):
    script = tmp_path / 'silent_cli.py'
    marker = script.with_suffix('.submitted')
    script.write_text(f"""import sys
from pathlib import Path

if '--help' in sys.argv:
    sys.exit(0)
if sys.stdin.read():
    Path(__file__).with_suffix('.submitted').touch()
sys.exit({exit_code})
""")
    monkeypatch.setattr(harness.prompt_rewrite, 'cli_args', lambda _: [sys.executable, str(script)])
    with pytest.raises(GenerationError) as issue:
        asyncio.run(harness.generate({**CONFIG, 'kind': 'agent', 'url': f'harness://{runtime}'}, 'Short script'))
    assert marker.is_file()
    assert issue.value.details.category == 'submission_unknown'
    assert issue.value.details.providerCode == 'harness_connection_lost'


@pytest.mark.parametrize('runtime', ['codex', 'claude'])
def test_completed_text_is_kept_when_the_cli_exits_with_an_error(tmp_path, monkeypatch, runtime):
    script = tmp_path / 'completed_cli.py'
    text = 'The final train leaves at midnight.'
    records = ([{'type': 'item.completed', 'item': {'type': 'agent_message', 'text': text}}, {'type': 'turn.completed'}]
               if runtime == 'codex' else [{'type': 'result', 'subtype': 'success', 'result': text}])
    script.write_text(f"""import sys

if '--help' in sys.argv:
    sys.exit(0)
sys.stdin.read()
for line in {[json.dumps(record) for record in records]!r}:
    print(line, flush=True)
sys.exit(1)
""")
    monkeypatch.setattr(harness.prompt_rewrite, 'cli_args', lambda _: [sys.executable, str(script)])
    artifact = asyncio.run(harness.generate({**CONFIG, 'kind': 'agent', 'url': f'harness://{runtime}'}, 'Short script'))
    assert artifact.data == text.encode()


def test_terminal_login_is_not_lost_during_cli_cleanup(tmp_path, monkeypatch):
    script = tmp_path / 'login.py'
    script.write_text("""import sys
sys.stdin.read()
print('{"type":"turn.failed","error":{"codexErrorInfo":"unauthorized"}}')
""")
    terminate = harness.prompt_rewrite.terminate

    async def slow_cleanup(*args, **kwargs):
        await terminate(*args, **kwargs)
        await asyncio.sleep(0.6)

    monkeypatch.setattr(harness, 'HARNESS_TURN_TIMEOUT_SECONDS', 0.5)
    monkeypatch.setattr(harness.prompt_rewrite, 'terminate', slow_cleanup)
    monkeypatch.setattr(harness.prompt_rewrite, 'cli_args', lambda _: [sys.executable, str(script)])
    with pytest.raises(GenerationError) as issue:
        asyncio.run(harness.generate({**CONFIG, 'kind': 'agent'}, 'Short script'))
    assert issue.value.details.category == 'authentication'


def test_text_turn_accepts_large_result_after_cli_retry(tmp_path, monkeypatch):
    script = tmp_path / 'retry.py'
    script.write_text("""import json, sys
sys.stdin.read()
print('{"type":"error","error":{"codexErrorInfo":"unauthorized"},"willRetry":true}')
print(json.dumps(dict(type='item.completed', item=dict(type='agent_message', text='a' * 100000))))
print('{"type":"turn.completed"}')
""")
    monkeypatch.setattr(harness.prompt_rewrite, 'cli_args', lambda _: [sys.executable, str(script)])
    artifact = asyncio.run(harness.generate({**CONFIG, 'kind': 'agent'}, 'Short script'))
    assert artifact.data == b'a' * 100000


@pytest.mark.parametrize('text', [pytest.param('\ufeff', id='bom'), '\ufeff  ', 'a\x00b', 42, None,
                                  pytest.param('剧' * 350000, id='oversized')])
def test_harness_rejects_unreadable_text_before_adoption(monkeypatch, text):
    async def response(*args, **kwargs):
        return text

    monkeypatch.setattr(harness.prompt_rewrite, 'rewrite', response)
    with pytest.raises(GenerationError) as issue:
        asyncio.run(harness.generate({**CONFIG, 'kind': 'agent'}, 'Short script'))
    assert issue.value.details.providerCode == 'harness_text_invalid'
    assert issue.value.details.providerStatus == 'failed'

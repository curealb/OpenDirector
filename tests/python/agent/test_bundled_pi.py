"""Exercise the desktop Pi bundle against the authenticated loopback gateway."""
import asyncio
from io import BytesIO
import json
import os
import shutil
from uuid import uuid4
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest
from PIL import Image
from visual_model_fixture import image_bytes

from opendirector.agent import bundled_pi, native, pi
from opendirector.agent.model_gateway import ModelGateway
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.chat_completions import ChatCompletions
from opendirector_api.main import create_app


pytestmark = pytest.mark.cpu
DESKTOP = Path(__file__).resolve().parents[3] / 'apps/desktop'
PI_CLI = DESKTOP / 'node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js'
PI = Path(os.environ.get('OPENDIRECTOR_TEST_PI_CLI', PI_CLI)).resolve()


def test_bundled_pi_does_not_modify_local_pi_or_persist_gateway_token(tmp_path):
    user = tmp_path / 'local'
    user.mkdir()
    (user / 'models.json').write_text('user catalog')
    env = {'PI_CODING_AGENT_DIR': str(user)}
    turn = tmp_path / 'turn'
    turn.mkdir()
    model = bundled_pi.configure(turn, env, model='org/custom:high', model_url='http://127.0.0.1:1234',
                                 token='turn-secret', input_modalities=['text', 'audio'])
    assert (user / 'models.json').read_text() == 'user catalog'
    assert Path(env['PI_CODING_AGENT_DIR']) == turn
    assert env['PI_OFFLINE'] == '1'
    catalog = (turn / 'models.json').read_text()
    assert 'turn-secret' not in catalog
    provider, name = model.split('/')
    entry, = json.loads(catalog)['providers'][provider]['models']
    assert entry['id'] == name and entry['input'] == ['text']


@pytest.mark.skipif(not PI.is_file() and 'OPENDIRECTOR_TEST_PI_CLI' not in os.environ,
                    reason='requires npm ci --prefix apps/desktop')
@pytest.mark.parametrize('scenario', ['text', 'vision', 'rejected'])
def test_real_pi_uses_gateway(tmp_path, scenario):
    posts = []
    config = {'url': 'https://model.test/v1', 'modelId': 'org/custom:high', 'apiKey': 'provider-secret'}

    def respond(request):
        posts.append(request)
        if scenario == 'rejected':
            return httpx.Response(400, json={'error': {'message': 'Unsupported model'}})
        if scenario == 'vision' and len(posts) == 1:
            call = {'index': 0, 'id': 'read-frame', 'type': 'function',
                    'function': {'name': 'read', 'arguments': json.dumps({'path': 'frame.png'})}}
            delta = {'role': 'assistant', 'tool_calls': [call]}
            reason = 'tool_calls'
        else:
            delta = {'role': 'assistant', 'content': 'OK'}
            reason = 'stop'
        data = {'choices': [{'index': 0, 'delta': delta, 'finish_reason': reason}]}
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                              content=f'data: {json.dumps(data)}\n\ndata: [DONE]\n\n')

    async def run():
        gateway = ModelGateway(config, 'low' if scenario == 'vision' else 'auto',
                               'turn-token', 'project', 'turn', httpx.MockTransport(respond))
        async with await asyncio.start_server(gateway.connect, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            env = dict(os.environ, HOME=str(tmp_path))
            model = bundled_pi.configure(tmp_path, env, model=config['modelId'],
                                         model_url=f'http://127.0.0.1:{port}', token=gateway.token,
                                         input_modalities=['text', 'image'] if scenario == 'vision' else ['text'])
            options = pi.command('node', session_dir=tmp_path / 'sessions', system='Describe',
                                 model=model, bundled=True)
            env['ELECTRON_RUN_AS_NODE'] = '1'
            args = [os.environ.get('OPENDIRECTOR_TEST_ELECTRON', 'node'), str(PI), *options[1:]]
            if scenario == 'vision':
                Image.new('RGB', (8, 8), 'red').save(tmp_path / 'frame.png')
            proc = await asyncio.create_subprocess_exec(
                *args, 'Describe', cwd=tmp_path, env=env, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL)
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), 20)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            assert b'provider-secret' not in stdout + stderr
            assert proc.returncode == 0 or scenario == 'rejected', stderr.decode()
            return [json.loads(line) for line in stdout.splitlines()]

    events = asyncio.run(run())
    assert len(posts) == (2 if scenario == 'vision' else 1)
    post = posts[-1]
    assert post.url == 'https://model.test/v1/chat/completions'
    assert post.headers['authorization'] == 'Bearer provider-secret'
    payload = json.loads(post.content)
    assert payload['model'] == config['modelId']
    assert payload['max_tokens'] == 8192
    assert 'store' not in payload
    if scenario == 'vision':
        assert payload['reasoning_effort'] == 'low'
        pixels, = image_bytes(payload['messages'])
        with Image.open(BytesIO(pixels)) as frame:
            assert frame.convert('RGB').getpixel((0, 0)) == (255, 0, 0)
    else:
        assert 'reasoning_effort' not in payload
    state = {}
    if scenario == 'rejected':
        with pytest.raises(ProjectError):
            for event in events:
                pi.events(event, state)
            pi.finish(state)
    else:
        assert [item for event in events for item in pi.events(event, state)] == [{'type': 'delta', 'text': 'OK'}]
        pi.finish(state)


def test_desktop_pi_migrates_default_and_resumes(tmp_path, monkeypatch):
    if not PI.is_file() and 'OPENDIRECTOR_TEST_PI_CLI' not in os.environ:
        pytest.skip('requires npm ci --prefix apps/desktop')
    monkeypatch.setenv('OPENDIRECTOR_DESKTOP_EXECUTABLE', os.environ.get('OPENDIRECTOR_TEST_ELECTRON') or shutil.which('node'))
    monkeypatch.setattr(native, 'BUNDLED', tmp_path / 'bundle')
    (native.BUNDLED / 'pi').mkdir(parents=True)
    monkeypatch.setattr(native, 'pi_entry', lambda: PI)
    skill = tmp_path / '.opendirector/skills/test-plan/SKILL.md'
    skill.parent.mkdir(parents=True)
    skill.write_text('---\nname: test-plan\ndescription: Create a test plan\n---\nUse the test fixture.')
    requests = []

    def provider(request):
        data = json.loads(request.content)
        requests.append(data)
        assert request.headers['authorization'] == 'Bearer provider-only'
        assert data['model'] == 'configured-model'
        if len(requests) == 2:
            command = 'opendirector asset write-text --name plan.md --text "Pi plan"'
            call = {'name': 'powershell' if os.name == 'nt' else 'bash',
                    'arguments': json.dumps({'command': command})}
            delta = {'tool_calls': [{'index': 0, 'id': 'save-plan', 'type': 'function', 'function': call}]}
        else:
            delta = {'content': f'Answer {len(requests)}'}
        frame = {'id': 'local', 'object': 'chat.completion.chunk', 'created': 1, 'model': data['model']}
        chunks = [{**frame, 'choices': [{'index': 0, 'delta': part, 'finish_reason': reason}]}
                  for part, reason in [({'role': 'assistant', **delta}, None),
                                       ({}, 'tool_calls' if 'tool_calls' in delta else 'stop')]]
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                              content=''.join(f'data: {json.dumps(c)}\n\n' for c in chunks) + 'data: [DONE]\n\n')

    local = LocalProjects(tmp_path)
    config = ModelConfigs(tmp_path).save('agent', 'http://mock.invalid/v1', 'configured-model', 'provider-only')
    app = create_app(local, chat_provider=ChatCompletions(httpx.MockTransport(provider)))
    with TestClient(app, headers={'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}) as client:
        pid = str(uuid4())
        path = f'/api/creation/projects/{pid}'
        assert client.post(path + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': 'Pi migration'}}).status_code == 200
        assert client.post(path + '/open').status_code == 200
        assert 'test-plan' in {s['name'] for s in client.get(path + '/assistant/skills').json()}

        def send(text, reply):
            turn = {'id': str(uuid4()), 'modelId': config['id'], 'runtime': 'default',
                    'text': text, 'skills': ['test-plan']}
            response = client.post(path + '/assistant/turns', json=turn)
            assert response.status_code == 200, response.text
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
            assert events[-1]['error'] is None, events[-1].get('error')
            message = events[-1]['conversation']['messages'][-1]
            assert message['text'] == reply and message['traceEngine'] == 'pi'
            assert 'provider-only' not in next(tmp_path.rglob(turn['id'] + '.pi.jsonl')).read_text()
            trace = next(tmp_path.rglob(turn['id'] + '.model.jsonl'))
            assert {json.loads(row)['turnId'] for row in trace.read_text().splitlines()} == {turn['id']}
            return turn

        send('Keep the first scene', 'Answer 1')
        saved = next(tmp_path.rglob('default-sessions/*/session.json'))
        previous = json.loads(saved.read_text())
        previous['selection'].pop('engine')
        previous['sessionId'] = 'old-opencode-session'
        saved.write_text(json.dumps(previous))
        turn = send('Save the plan', 'Answer 3')
        assert 'Keep the first scene' in json.dumps(requests[1]['messages'])
        assert 'Create a test plan' in json.dumps(requests[1]['messages'])
        assert 'applied' in json.dumps(requests[2]['messages'])
        assert '已接受' in client.post(path + '/assistant/turns', json=turn).text
        assert [asset['name'] for asset in client.get(path).json()['assets']] == ['plan.md']
        current = json.loads(saved.read_text())
        assert current['sessionId'] != previous['sessionId']
        send('Continue', 'Answer 4')
        assert json.loads(saved.read_text())['sessionId'] == current['sessionId']
        assert 'Save the plan' in json.dumps(requests[3]['messages'])
        assert len(requests) == 4
        session = next(tmp_path.rglob(f"*_{current['sessionId']}.jsonl"))
        session.rename(session.with_suffix('.missing'))
        send('Recover', 'Answer 5')
        assert 'Keep the first scene' in json.dumps(requests[4]['messages'])
        assert json.loads(saved.read_text())['sessionId'] != current['sessionId']

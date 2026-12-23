"""A message sent while a turn runs is queued and runs when that turn ends.

#379: the project accepts one reply at a time, so a supplementary message used
to be refused outright. These cases pin the delivery guarantee: the message is
stored at once, it runs in order after the active turn, and stopping or
rejecting cannot leave a message that runs later by surprise.
"""
from contextlib import contextmanager
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api.main import create_app
from opendirector_api import agent


def frames(response):
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


def wait_until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


def replay(events, after=0):
    """Collect one chain's replay exactly as a viewer receives it."""
    async def collect():
        return [json.loads(chunk.removeprefix('data: '))
                for chunk in [item async for item in events.follow(after)]]
    return asyncio.run(collect())


async def empty_skills(*args):
    return []


@contextmanager
def make_assistant_case(tmp_path, monkeypatch, *, saved_models=False):
    """A project whose first turn blocks until the test lets it finish."""
    contexts = []
    gate = {'started': threading.Event(), 'release': threading.Event(), 'earlier': []}

    async def stream(self, run):
        contexts.append(run.messages)
        gate['earlier'].append(run.earlier_references)
        gate.setdefault('runs', []).append(run)
        gate['started'].set()
        yield {'type': 'delta', 'text': '收到：' + run.messages[-1]['content']}
        await asyncio.to_thread(gate['release'].wait, 10)
        yield {'type': 'delta', 'text': '｜完'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)
    if not saved_models:
        from opendirector.infrastructure.model_configs import ModelConfigs
        config = {'id': str(uuid4()), 'modelId': 'test-model', 'kind': 'agent', 'url': 'http://models.test/v1',
                  'connectionType': 'api', 'protocol': 'openai', 'authMode': 'none', 'apiKey': ''}
        monkeypatch.setattr(ModelConfigs, 'resolve', lambda *args, **kwargs: dict(config))
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
        'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}) as client:
        pid = str(uuid4())
        root = f'/api/creation/projects/{pid}'
        assert client.post(root + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': '排队'}}).status_code == 200
        assert client.post(root + '/open').status_code == 200
        try:
            yield client, root + '/assistant', contexts, gate
        finally:
            # A cancelled run is still waiting on this gate in a worker thread;
            # releasing it lets the client shut down without waiting out the wait.
            gate['release'].set()


@pytest.fixture
def assistant(tmp_path, monkeypatch):
    with make_assistant_case(tmp_path, monkeypatch) as value:
        yield value



@pytest.fixture
def assistant_with_saved_models(tmp_path, monkeypatch):
    with make_assistant_case(tmp_path, monkeypatch, saved_models=True) as value:
        yield value


@pytest.fixture
def gated(tmp_path, monkeypatch):
    """A project whose every turn waits for a release of its own."""
    contexts = []
    gates = {}

    async def stream(self, run):
        text = run.messages[-1]['content']
        contexts.append(text)
        gates.setdefault(text, threading.Event())
        yield {'type': 'delta', 'text': '收到：' + text}
        assert await asyncio.to_thread(gates[text].wait, 10), text
        yield {'type': 'delta', 'text': '｜完'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)
    from opendirector.infrastructure.model_configs import ModelConfigs
    config = {'id': str(uuid4()), 'modelId': 'test-model', 'kind': 'agent', 'url': 'http://models.test/v1',
              'connectionType': 'api', 'protocol': 'openai', 'authMode': 'none', 'apiKey': ''}
    monkeypatch.setattr(ModelConfigs, 'resolve', lambda *args, **kwargs: dict(config))
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
        'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}) as client:
        pid = str(uuid4())
        root = f'/api/creation/projects/{pid}'
        assert client.post(root + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': '续读'}}).status_code == 200
        assert client.post(root + '/open').status_code == 200
        try:
            yield client, root + '/assistant', contexts, gates
        finally:
            for waiting in gates.values():
                waiting.set()


@pytest.mark.parametrize('endpoint', ['turns', 'messages'])
def test_builtin_chat_rejects_harness_text_source_before_accepting(assistant_with_saved_models, tmp_path, endpoint):
    from opendirector.infrastructure.model_configs import ModelConfigs

    client, path, contexts, gate = assistant_with_saved_models
    configs = ModelConfigs(tmp_path)
    configs.save_harness_capabilities('codex', ['agent'])
    _, revision = configs.harness_for_verification('codex', 'agent')
    configs.mark_harness_verified('codex', 'agent', revision, 'a' * 64)
    source = configs.harness_sources()[0]['id']
    before = client.get(path).json()
    gate['release'].set()
    response = client.post(f'{path}/{endpoint}', json={
        'id': str(uuid4()), 'conversationId': before['conversationId'], 'runtime': 'default',
        'text': 'First', 'modelId': source, 'modelSelections': {'agent': source},
    })
    assert response.status_code == 409, response.text
    assert not contexts and client.get(path).json()['messages'] == before['messages']


@pytest.mark.parametrize('damage_before', ['send', 'queued_reply'])
def test_regular_model_turns_survive_unreadable_harness_settings(assistant_with_saved_models, tmp_path, damage_before):
    from opendirector.domain.creation.harness_sources import harness_config
    from opendirector.infrastructure.model_configs import ModelConfigs

    client, path, contexts, gate = assistant_with_saved_models
    configs = ModelConfigs(tmp_path)
    standard = configs.save('agent', 'http://models.test/v1', 'ordinary-text', '', auth_mode='none')
    harness_id = harness_config('codex', 'image')['id']
    cid = client.get(path).json()['conversationId']
    first = {'id': str(uuid4()), 'runtime': 'default', 'conversationId': cid, 'text': 'First',
             'modelId': standard['id'], 'modelSelections': {'agent': standard['id']}}
    second = {**first, 'id': str(uuid4()), 'text': 'Second',
              'modelSelections': {'agent': standard['id'], 'image': harness_id}}

    if damage_before == 'send':
        configs.harness_path.write_text('{', encoding='utf-8')

    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/turns', json=first)
        try:
            assert gate['started'].wait(3), running.result(timeout=3).text
            queued = client.post(path + '/messages', json=second)
            assert queued.status_code == 202, queued.text
            configs.harness_path.write_text('{', encoding='utf-8')
            response = client.get('/api/harness-generation')
            assert response.status_code == 409 and response.json()['code'] == 'harness_settings'
        finally:
            gate['release'].set()
        events = frames(running.result(timeout=10))

    assert [(event['turnId'], event['error']) for event in events if event['type'] == 'end'] == [
        (first['id'], None), (second['id'], None),
    ]
    assert len(contexts) == 2
    for context in contexts:
        _, _, preferences = context[-1]['content'].partition('User model preferences for this turn: ')
        assert json.loads(preferences.splitlines()[0])['agent'] == {
            'modelConfigId': standard['id'], 'modelName': 'ordinary-text',
        }
    assert configs.harness_path.read_text(encoding='utf-8') == '{'


@pytest.mark.parametrize('automatic', [True, False])
def test_image_selection_intent_is_pinned_to_each_accepted_turn(assistant, automatic):
    client, path, _, gate = assistant
    cid = client.get(path).json()['conversationId']
    image = str(uuid4())
    first = {'id': str(uuid4()), 'runtime': 'default', 'conversationId': cid, 'text': 'First',
             'modelSelections': {'image': image}, 'automaticImageSelection': automatic}
    second = {**first, 'id': str(uuid4()), 'text': 'Second', 'automaticImageSelection': not automatic}
    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/turns', json=first)
        try:
            assert gate['started'].wait(2), running.result(timeout=3).text
            queued = client.post(path + '/messages', json=second)
            assert queued.status_code == 202, queued.text
        finally:
            gate['release'].set()
        assert running.result(timeout=10).status_code == 200
    assert [(r.model_selections['image'], r.automatic_image_selection) for r in gate['runs']] == [
        (image, automatic), (image, not automatic)]
    saved = [m for m in client.get(path).json()['messages'] if m['role'] == 'user']
    assert [m['automaticImageSelection'] for m in saved] == [automatic, not automatic]


def test_supplementary_message_waits_for_the_running_turn_and_then_runs(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_supplementary_message_waits_for_the_running_turn_and_then_runs(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_supplementary_message_that_cannot_run_is_rejected_before_it_is_queued(assistant, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_idle_message_endpoint_starts_a_turn_and_keeps_message_ids_unique(assistant)


def check_supplementary_message_waits_for_the_running_turn_and_then_runs(assistant):
    client, path, contexts, gate = assistant
    cid = client.get(path).json()['conversationId']
    first, second = str(uuid4()), str(uuid4())
    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/turns', json={
            'id': first, 'runtime': 'default', 'conversationId': cid, 'text': '先做这个'})
        assert gate['started'].wait(5)
        assert client.put(path + '/draft', json={'conversationId': cid, 'draft': '再补一句'}).status_code == 200
        sent = client.post(path + '/messages', json={
            'id': second, 'runtime': 'default', 'conversationId': cid, 'text': '再补一句'})
        assert sent.status_code == 202, sent.text
        assert sent.json()['queued']['status'] == 'queued'
        assert sent.json()['queued']['id'] == second and sent.json()['turnId'] == first
        # The viewer sees the supplementary message at once, without waiting.
        waiting = client.get(path).json()
        assert [item['status'] for item in waiting['messages']] == ['complete', 'streaming', 'queued']
        assert waiting['activeTurnId'] == first
        assert waiting['draft'] == ''
        # The ordering counter stays server-side: a view echoes the read model
        # back as a draft, and Draft forbids members it does not declare.
        assert 'queueSeq' not in waiting
        assert waiting['messages'][-1]['queueSeq'] == 1
        gate['release'].set()
        events = frames(running.result(timeout=10))

    ending = [event for event in events if event['type'] == 'end']
    # The message is queued, not merged: it becomes its own turn on the same stream.
    assert [event['turnId'] for event in ending] == [first, second]
    assert ending[0]['nextTurnId'] == second
    assert ending[-1]['nextTurnId'] is None and ending[-1]['error'] is None
    messages = ending[-1]['conversation']['messages']
    assert [(item['role'], item['status']) for item in messages] == [
        ('user', 'complete'), ('assistant', 'complete'), ('user', 'complete'), ('assistant', 'complete')]
    assert [item['text'] for item in messages if item['role'] == 'assistant'] == [
        '收到：先做这个｜完', '收到：再补一句｜完']
    assert [context[-1]['content'] for context in contexts] == ['先做这个', '再补一句']
    assert 'activeTurnId' not in client.get(path).json()


def test_one_stream_carries_every_turn_and_replays_from_a_cursor():
    events = agent.RunEvents()
    events.put({'type': 'start'})
    events.put({'type': 'end', 'turnId': 't1', 'nextTurnId': 't2'})
    events.put({'type': 'start'})
    events.put({'type': 'end', 'turnId': 't2', 'nextTurnId': None})

    # An end that names the next turn does not close the stream: the queued
    # message runs on the connection the viewer already has open.
    assert [frame['seq'] for frame in replay(events)] == [0, 1, 2, 3]
    assert [frame['seq'] for frame in replay(events, 2)] == [2, 3]
    # A cursor past the end of a finished chain ends at once instead of waiting.
    assert replay(events, 9) == []


def test_events_endpoint_resumes_from_the_cursor_the_viewer_sent(assistant, monkeypatch):
    client, path, _, gate = assistant
    seen = []
    original = agent.RunEvents.follow

    async def recorded(self, after=0, **kwargs):
        seen.append(after)
        async for item in original(self, after, **kwargs):
            yield item

    monkeypatch.setattr(agent.RunEvents, 'follow', recorded)
    cid = client.get(path).json()['conversationId']
    turn = str(uuid4())
    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/turns', json={
            'id': turn, 'runtime': 'default', 'conversationId': cid, 'text': '长任务'})
        assert gate['started'].wait(5)
        tail = pool.submit(client.get, path + f'/turns/{turn}/events?after=1')
        assert wait_until(lambda: len(seen) >= 2), seen
        gate['release'].set()
        resumed = frames(tail.result(timeout=10))
        whole = frames(running.result(timeout=10))

    assert seen == [0, 1]
    # The viewer receives exactly the frames that follow the one it already has.
    assert resumed == whole[1:]


def test_stop_cancels_the_chain_and_leaves_queued_messages_cancelled(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_stop_cancels_the_chain_and_leaves_queued_messages_cancelled(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_cancelled_requests_and_references_stay_in_history_only(assistant)


def check_stop_cancels_the_chain_and_leaves_queued_messages_cancelled(assistant):
    client, path, contexts, gate = assistant
    cid = client.get(path).json()['conversationId']
    first, second = str(uuid4()), str(uuid4())
    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/turns', json={
            'id': first, 'runtime': 'default', 'conversationId': cid, 'text': '做到一半'})
        assert gate['started'].wait(5)
        assert client.post(path + '/messages', json={
            'id': second, 'runtime': 'default', 'conversationId': cid, 'text': '还没轮到'}).status_code == 202
        assert client.post(path + f'/turns/{first}/stop').status_code == 200
        events = frames(running.result(timeout=10))

    assert events[-1]['type'] == 'end' and events[-1]['nextTurnId'] is None
    # Stopping ends the whole chain: the queued message never runs, and it stays
    # readable so the user can send it again deliberately.
    assert [item['status'] for item in client.get(path).json()['messages']] == [
        'complete', 'stopped', 'cancelled']
    assert len(contexts) == 1


def check_cancelled_requests_and_references_stay_in_history_only(assistant):
    client, path, contexts, gate = assistant
    base = path.removesuffix('/assistant')
    asset = client.post(base + '/commands', json={
        'projectId': base.rsplit('/', 1)[1], 'commandId': str(uuid4()), 'type': 'asset.writeText',
        'payload': {'name': 'unused.md', 'text': 'draft'}}).json()['changed'][0]['id']
    first = str(uuid4())
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(client.post, path + '/turns', json={'id': first, 'text': 'opening'})
        assert gate['started'].wait(5)
        for text in ('discard one', 'discard two'):
            queued = client.post(path + '/messages', json={'id': str(uuid4()), 'text': text, 'assets': [asset]})
            assert queued.status_code == 202
        assert client.post(path + f'/turns/{first}/stop').is_success
        gate['release'].set()
        pending.result(timeout=5)

    for text, assets in (('continue', []), ('discard one', [asset]), ('next', [])):
        result = client.post(path + '/turns', json={'id': str(uuid4()), 'text': text, 'assets': assets})
        assert frames(result)[-1]['error'] is None
    saved = client.get(path).json()['messages']
    assert [row['text'] for row in saved if row['status'] == 'cancelled'] == ['discard one', 'discard two']
    assert saved[2]['turnReferences'][0]['asset']['assetId'] == asset
    assert [row['content'] for row in contexts[1] if row['role'] == 'user'] == ['opening', 'continue']
    assert [row['content'].splitlines()[0] for row in contexts[2] if row['role'] == 'user'] == [
        'opening', 'continue', 'discard one']
    assert gate['earlier'][:3] == [(), (), ()]
    assert [str(ref.id) for ref in gate['earlier'][3]] == [saved[-4]['turnReferences'][0]['id']]


def check_supplementary_message_that_cannot_run_is_rejected_before_it_is_queued(assistant, monkeypatch):
    client, path, contexts, gate = assistant
    cid = client.get(path).json()['conversationId']
    first = str(uuid4())
    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/turns', json={
            'id': first, 'runtime': 'default', 'conversationId': cid, 'text': '先做'})
        assert gate['started'].wait(5)
        before = len(client.get(path).json()['messages'])
        monkeypatch.setattr(agent, 'runtime_available', lambda _: False)
        missing = client.post(path + '/messages', json={
            'id': str(uuid4()), 'runtime': 'codex', 'conversationId': cid, 'text': '发不出去'})
        assert missing.status_code == 503 and '未安装' in missing.json()['detail']
        monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
        stale = client.post(path + '/messages', json={
            'id': str(uuid4()), 'runtime': 'default', 'conversationId': str(uuid4()), 'text': '发错会话'})
        assert stale.status_code == 409
        # A rejected message is visible to the sender now, not after the active turn:
        # the queue never holds work that was known to be unsendable.
        assert len(client.get(path).json()['messages']) == before
        gate['release'].set()
        frames(running.result(timeout=10))
    assert len(contexts) == 1


def check_idle_message_endpoint_starts_a_turn_and_keeps_message_ids_unique(assistant):
    client, path, _, gate = assistant
    cid = client.get(path).json()['conversationId']
    turn = str(uuid4())
    with ThreadPoolExecutor() as pool:
        started = pool.submit(client.post, path + '/messages', json={
            'id': turn, 'runtime': 'default', 'conversationId': cid, 'text': '直接说'})
        assert gate['started'].wait(5)
        gate['release'].set()
        response = started.result(timeout=10)

    # With nothing running the same endpoint starts the turn, so a client never
    # has to guess whether the active turn has already finished.
    assert response.status_code == 200
    events = frames(response)
    assert events[0]['type'] == 'start'
    assert events[-1]['conversation']['messages'][-1]['text'] == '收到：直接说｜完'
    duplicate = client.post(path + '/messages', json={
        'id': turn, 'runtime': 'default', 'conversationId': cid, 'text': '重复发送'})
    assert duplicate.status_code == 409


def test_a_viewer_that_lost_the_stream_resumes_through_the_turn_it_remembers(gated, monkeypatch):
    """Reconnecting between two turns still finds the chain.

    The viewer knows the turn it was watching, not the one that started while it
    was away. Refusing that turn would leave it with a frozen conversation until
    it thought to reload.
    """
    client, path, contexts, gates = gated
    cid = client.get(path).json()['conversationId']
    first, second = str(uuid4()), str(uuid4())
    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/turns', json={
            'id': first, 'runtime': 'default', 'conversationId': cid, 'text': '先做这个'})
        assert wait_until(lambda: '先做这个' in gates)
        assert client.post(path + '/messages', json={
            'id': second, 'runtime': 'default', 'conversationId': cid, 'text': '再补一句'}).status_code == 202
        gates['先做这个'].set()
        assert wait_until(lambda: '再补一句' in gates), contexts
        # A turn from somewhere else is still refused: only this chain's own
        # finished turn is enough to find this chain.
        assert client.get(path + f'/turns/{uuid4()}/events').status_code == 404
        attached = threading.Event()
        follow = agent.RunEvents.follow

        async def observe(events, after=0, **kwargs):
            async for chunk in follow(events, after, **kwargs):
                yield chunk
                attached.set()

        monkeypatch.setattr(agent.RunEvents, 'follow', observe)
        reconnect = pool.submit(client.get, path + f'/turns/{first}/events')
        try:
            assert attached.wait(3), 'No replay while the second turn was active'
        finally:
            gates['再补一句'].set()
        response = reconnect.result(timeout=10)
        assert response.status_code == 200
        resumed = frames(response)
        whole = frames(running.result(timeout=10))

    assert resumed == whole
    assert [context for context in contexts] == ['先做这个', '再补一句']


class ManualClock:
    """Monotonic clock that only moves when a test says so."""
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def advance(self, milliseconds):
        self.now += milliseconds / 1000


@pytest.fixture
def manual(monkeypatch):
    fake = ManualClock()
    monkeypatch.setattr(agent, '_monotonic', fake.monotonic)
    return fake


def replies(client, path):
    return [item for item in client.get(path).json()['messages'] if item['role'] == 'assistant']


def trace_of(client, path):
    cid = client.get(path).json()['conversationId']
    return {turn['id']: turn for turn in client.get(f'{path}/conversations/{cid}/trace').json()['turns']}


def start_chain(pool, client, path, cid, first, second, gates, contexts, endpoint='/messages'):
    """Run `first` (through `endpoint`) and queue `second` behind it; return the first request's future."""
    running = pool.submit(client.post, path + endpoint, json={
        'id': first, 'runtime': 'default', 'conversationId': cid, 'text': 'a'})
    assert wait_until(lambda: 'a' in contexts)
    queued = client.post(path + '/messages', json={
        'id': second, 'runtime': 'default', 'conversationId': cid, 'text': 'b'})
    assert queued.status_code == 202, queued.text
    return running


def test_idle_message_and_dispatched_queued_turn_each_get_their_own_timing(gated, manual):
    client, path, contexts, gates = gated
    cid = client.get(path).json()['conversationId']
    first, second = str(uuid4()), str(uuid4())
    with ThreadPoolExecutor() as pool:
        running = start_chain(pool, client, path, cid, first, second, gates, contexts)
        # The queued message waits one second; its own run later takes 250 ms.
        manual.advance(1000)
        gates['a'].set()
        assert wait_until(lambda: 'b' in contexts)
        manual.advance(250)
        gates['b'].set()
        events = frames(running.result(timeout=10))
    assert [event['turnId'] for event in events if event['type'] == 'end'] == [first, second]
    one, two = replies(client, path)
    assert (one['status'], two['status']) == ('complete', 'complete')
    assert one['durationMs'] == 1000
    assert two['durationMs'] == 250
    for reply in (one, two):
        assert reply['startedAt'] and reply['finishedAt']
    # The chat view and the trace endpoint report the same persisted values.
    turns = trace_of(client, path)
    for message, reply in ((first, one), (second, two)):
        turn = turns[message]
        assert (turn['startedAt'], turn['finishedAt'], turn['durationMs']) == (
            reply['startedAt'], reply['finishedAt'], reply['durationMs'])


def test_dispatched_turn_started_by_the_idle_message_endpoint_is_timed(gated, manual):
    client, path, contexts, gates = gated
    cid = client.get(path).json()['conversationId']
    turn = str(uuid4())
    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/messages', json={
            'id': turn, 'runtime': 'default', 'conversationId': cid, 'text': 'a'})
        assert wait_until(lambda: 'a' in contexts)
        manual.advance(250)
        gates['a'].set()
        assert running.result(timeout=10).status_code == 200
    reply = replies(client, path)[0]
    assert reply['durationMs'] == 250 and reply['startedAt'] and reply['finishedAt']
    assert trace_of(client, path)[turn]['durationMs'] == 250


def test_stop_and_interruption_of_a_dispatched_turn_keep_its_duration(gated, manual, monkeypatch):
    client, path, contexts, gates = gated
    cid = client.get(path).json()['conversationId']
    stopped, failed, plain = str(uuid4()), str(uuid4()), str(uuid4())
    real = agent.AgentRuntimes.stream

    async def stream(self, run):
        text = run.messages[-1]['content']
        if text == 'boom':
            contexts.append(text)
            await asyncio.to_thread(gates.setdefault('boom', threading.Event()).wait, 10)
            raise RuntimeError('原始错误')
        async for event in real(self, run):
            yield event

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with ThreadPoolExecutor() as pool:
        running = start_chain(pool, client, path, cid, plain, stopped, gates, contexts)
        gates['a'].set()
        assert wait_until(lambda: 'b' in contexts)
        manual.advance(250)
        assert client.post(path + f'/turns/{stopped}/stop').status_code == 200
        ends = [event for event in frames(running.result(timeout=10)) if event['type'] == 'end']
    assert [(event['turnId'], event['nextTurnId']) for event in ends] == [(plain, stopped), (stopped, None)]
    done = replies(client, path)
    assert ends[-1]['conversation']['messages'][-1] == done[1]
    assert [item['status'] for item in done] == ['complete', 'stopped']
    assert done[1]['durationMs'] == 250 and done[1]['startedAt'] and done[1]['finishedAt']
    assert trace_of(client, path)[stopped]['durationMs'] == 250

    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/messages', json={
            'id': failed, 'runtime': 'default', 'conversationId': cid, 'text': 'boom'})
        assert wait_until(lambda: contexts.count('boom') == 1)
        manual.advance(250)
        gates['boom'].set()
        running.result(timeout=10)
    last = replies(client, path)[-1]
    assert last['status'] == 'interrupted' and last['durationMs'] == 250
    assert trace_of(client, path)[failed]['durationMs'] == 250


def test_background_dispatch_preserves_draft_saved_after_queueing(gated):
    client, path, contexts, gates = gated
    cid = client.get(path).json()['conversationId']
    other, first, second = (str(uuid4()) for _ in range(3))
    draft = dict(conversationId=cid, draft='Keep this draft', draftContent=[{'type': 'text', 'text': 'Keep this draft'}],
                 skills=['screenplay'], assets=[{'id': str(uuid4()), 'name': 'notes.txt'}])
    with ThreadPoolExecutor() as pool:
        pending = start_chain(pool, client, path, cid, first, second, gates, contexts)
        try:
            assert client.put(path + '/draft', json=draft).status_code == 200
            assert client.post(path + '/conversations', json={'id': other}).status_code == 200
            gates['a'].set()
            assert wait_until(lambda: 'b' in gates)
            saved = client.get(path + '/conversations/' + cid).json()
            assert saved['activeTurnId'] == second
            assert {key: saved[key] for key in draft} == draft
        finally:
            for gate in gates.values():
                gate.set()
        assert frames(pending.result(timeout=5))[-1]['error'] is None
    assert client.get(path).json()['conversationId'] == other
    reopened = client.post(path + '/conversations/' + cid + '/activate').json()
    assert {key: reopened[key] for key in draft} == draft


def test_turn_event_conversations_use_the_initiating_client_draft_partition(gated):
    client, path, contexts, gates = gated
    cid = client.get(path).json()['conversationId']
    header_a = {'X-OpenDirector-Client-Partition': 'client-a'}
    assert client.put(path + '/draft', json={'conversationId': cid, 'draft': 'default secret'}).status_code == 200
    turn = str(uuid4())
    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/turns', headers=header_a, json={
            'id': turn, 'runtime': 'default', 'conversationId': cid, 'text': 'a'})
        assert wait_until(lambda: 'a' in contexts)
        gates['a'].set()
        response = running.result(timeout=10)
    assert response.status_code == 200, response.text
    events = frames(response)
    start = next(event for event in events if event['type'] == 'start')
    end = next(event for event in events if event['type'] == 'end')
    assert start['conversation']['draft'] == ''
    assert end['conversation']['draft'] == ''


def test_background_dispatch_uses_the_queued_client_draft_partition(gated, monkeypatch):
    attached = threading.Event()
    follow = agent.RunEvents.follow

    async def observe(self, *args, **kwargs):
        if kwargs.get('client_id') == 'client-b':
            attached.set()
        async for frame in follow(self, *args, **kwargs):
            yield frame

    monkeypatch.setattr(agent.RunEvents, 'follow', observe)
    client, path, contexts, gates = gated
    cid = client.get(path).json()['conversationId']
    header_a = {'X-OpenDirector-Client-Partition': 'client-a'}
    header_b = {'X-OpenDirector-Client-Partition': 'client-b'}
    assert client.put(path + '/draft', json={'conversationId': cid, 'draft': 'default secret'}).status_code == 200
    assert client.put(path + '/draft', headers=header_b,
                      json={'conversationId': cid, 'draft': 'b draft'}).status_code == 200
    first, second = str(uuid4()), str(uuid4())
    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/turns', headers=header_a, json={
            'id': first, 'runtime': 'default', 'conversationId': cid, 'text': 'a'})
        assert wait_until(lambda: 'a' in contexts)
        queued = client.post(path + '/messages', headers=header_b, json={
            'id': second, 'runtime': 'default', 'conversationId': cid, 'text': 'b'})
        assert queued.status_code == 202, queued.text
        gates['a'].set()
        assert wait_until(lambda: 'b' in contexts)
        viewer = pool.submit(client.get, path + f'/turns/{second}/events', headers=header_b)
        try:
            assert attached.wait(5)
        finally:
            gates['b'].set()
        response = running.result(timeout=10)
    assert response.status_code == 200, response.text
    assert 'b draft' not in response.text
    events = frames(viewer.result(timeout=10))
    assert events[0]['conversation']['draft'] == ''
    next_end = next(event for event in events if event['type'] == 'end' and event.get('nextTurnId') == second)
    final_end = next(event for event in events if event['type'] == 'end' and event['turnId'] == second)
    assert next_end['conversation']['draft'] == 'b draft'
    assert final_end['conversation']['draft'] == 'b draft'

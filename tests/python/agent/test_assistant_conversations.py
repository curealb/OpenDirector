from contextlib import contextmanager
import asyncio
from opendirector.agent import conversations as disk_store
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import threading
import time
from uuid import UUID, uuid4, uuid5

from fastapi.testclient import TestClient
import pytest

from opendirector.agent.budget import estimate_context
from opendirector.agent.decisions import AskUserInput, UpdatePlanInput
from opendirector.agent.native import NativeRuntime
from opendirector.infrastructure import local_projects, recycle
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api.main import create_app
from opendirector_api import agent


pytestmark = pytest.mark.cpu
runtime_stream = agent.AgentRuntimes.stream


def conversation_dir(tmp_path):
    return next(tmp_path.rglob('agent-runs/conversations'))


def conversation_stream_path(tmp_path, cid=None):
    root = conversation_dir(tmp_path)
    if cid is None:
        cid = json.loads((root / 'state.json').read_text(encoding='utf-8'))['activeId']
    return root / 'streams' / f'{cid}.jsonl'


def conversation_file(tmp_path, cid=None):
    return conversation_stream_path(tmp_path, cid)


def stream_messages(path):
    blocks = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line]
    messages, _ = disk_store._fold_blocks(blocks)
    return messages


def conversation_messages(tmp_path, cid=None):
    return stream_messages(conversation_file(tmp_path, cid))


def append_stream_block(path, block):
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(block, ensure_ascii=False) + '\n')


def frames(response):
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


async def empty_skills(*args):
    return []


@contextmanager
def make_assistant_case(tmp_path, monkeypatch):
    contexts = []
    async def stream(self, run):
        contexts.append(run.messages)
        yield {'type': 'delta', 'text': '先检查。'}
        yield {'type': 'tool', 'id': 'a', 'name': 'read_project', 'status': 'running'}
        yield {'type': 'tool', 'id': 'b', 'name': 'read_project', 'status': 'running'}
        yield {'type': 'tool', 'id': 'a', 'name': 'read_project', 'status': 'complete'}
        yield {'type': 'tool', 'id': 'b', 'name': 'read_project', 'status': 'failed', 'error': '读取失败'}
        yield {'type': 'delta', 'text': '\n已检查。'}
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)
    from opendirector.infrastructure.model_configs import ModelConfigs
    config = {'id': str(uuid4()), 'modelId': 'test-model', 'kind': 'agent', 'url': 'http://models.test/v1',
              'connectionType': 'api', 'protocol': 'openai', 'authMode': 'none', 'apiKey': ''}

    def resolve(self, config_id, kind, *, include_harness=True):
        return dict(config, id=str(config_id) if config_id not in (None, 'None', '') else config['id'])

    monkeypatch.setattr(ModelConfigs, 'resolve', resolve)
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
        'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}) as client:
        pid = str(uuid4())
        root = f'/api/creation/projects/{pid}'
        assert client.post(root + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': '多对话'}}).status_code == 200
        assert client.post(root + '/open').status_code == 200
        yield client, root + '/assistant', contexts


@pytest.fixture
def assistant(tmp_path, monkeypatch):
    with make_assistant_case(tmp_path, monkeypatch) as value:
        yield value


def send(client, path, conversation_id, text, headers=None, turn_id=None):
    response = client.post(path + '/turns', headers=headers, json={'id': turn_id or str(uuid4()),
        'runtime': 'default', 'conversationId': conversation_id, 'text': text})
    assert response.status_code == 200, response.text
    return response


def test_agent_turns_use_the_runtime_work_root(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_agent_turns_use_the_runtime_work_root(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_agent_turns_prune_old_runtime_work(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_a_replaced_reply_streams_and_persists_the_final_text(assistant, monkeypatch, tmp_path)


def check_agent_turns_use_the_runtime_work_root(assistant, monkeypatch, tmp_path):
    client, path, _ = assistant
    seen = {}

    async def stream(self, run):
        seen.update(root=run.runtime_root, turn=run.turn_id, work=run.work_directory())
        yield {'type': 'delta', 'text': 'ok'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    cid = client.get(path).json()['conversationId']
    events = frames(send(client, path, cid, 'hello'))
    assert events[-1]['conversation']['messages'][-1]['status'] == 'complete'
    root = tmp_path / '.opendirector' / 'agent-work'
    project_id = path.rsplit('/', 2)[-2]
    assert seen['root'] == root
    assert seen['work'] == root / project_id / str(seen['turn']) / 'work'
    assert not list(tmp_path.glob('projects/*/agent-runs/*/work'))
    conversations = next(tmp_path.glob('projects/*/agent-runs/conversations'))
    assert (conversations / 'state.json').is_file()
    assert (conversations / 'summaries.json').is_file()
    assert (conversations / 'streams' / f'{cid}.jsonl').is_file()
    assert (conversations / 'drafts').is_dir()
    assert (conversations / 'archive').is_dir()


def check_agent_turns_prune_old_runtime_work(assistant, monkeypatch, tmp_path):
    client, path, _ = assistant
    project = next(tmp_path.glob('projects/*'))
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / path.rsplit('/', 2)[-2]
    stamps = []
    for index in range(22):
        turn = uuid4()
        work = scope / str(turn) / 'work'
        work.mkdir(parents=True)
        trace = project / 'agent-runs' / f'{turn}.pi.jsonl'
        trace.parent.mkdir(exist_ok=True)
        trace.write_text('{}', encoding='utf-8')
        stamp = time.time() - 1000 + index
        stamps.append((stamp, str(turn)))
        for item in (work, work.parent, trace):
            os.utime(item, (stamp, stamp))

    async def stream(self, run):
        yield {'type': 'delta', 'text': 'ok'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    cid = client.get(path).json()['conversationId']
    frames(send(client, path, cid, 'hello'))
    removed = [turn for _, turn in sorted(stamps)[:2]]
    assert not any((scope / turn).exists() for turn in removed)
    timing_only = len(list((project / 'agent-runs' / 'timing').glob('*.json')))
    assert len([item for item in scope.iterdir() if item.is_dir()]) == 20 - timing_only
    state = json.loads((scope / 'prune-state.json').read_text(encoding='utf-8'))
    assert state['removedTurns'] == 2 + timing_only


def check_a_replaced_reply_streams_and_persists_the_final_text(assistant, monkeypatch, tmp_path):
    client, path, _ = assistant
    async def stream(self, run):
        yield {'type': 'delta', 'text': 'Draft that the harness revised'}
        yield {'type': 'replace', 'text': 'Final reply'}
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    cid = client.get(path).json()['conversationId']
    events = frames(send(client, path, cid, 'Revise'))
    assert [event['type'] for event in events if event['type'] in {'delta', 'replace'}] == ['delta', 'replace']
    saved = events[-1]['conversation']['messages'][-1]
    assert (saved['text'], saved['status']) == ('Final reply', 'complete')
    assert client.get(path).json()['messages'][-1]['text'] == 'Final reply'
    assert conversation_messages(tmp_path)[-1]['text'] == 'Final reply'


def test_conversation_reads_remain_available_during_canvas_publication(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_conversation_reads_remain_available_during_canvas_publication(assistant, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_http_session_close_serializes_with_draft_save(assistant, monkeypatch)


def check_conversation_reads_remain_available_during_canvas_publication(assistant, monkeypatch):
    client, path, _ = assistant
    project = path.removesuffix('/assistant')
    pid = project.rsplit('/', 1)[1]
    saved = client.put(path + '/draft', json={'draft': 'Keep this draft'}).json()
    journaled, resume = threading.Event(), threading.Event()

    def pause(self, stage):
        if stage == 'bundle_written':
            journaled.set()
            assert resume.wait(10)

    monkeypatch.setattr(CreationProjects, '_checkpoint', pause)
    command = {'type': 'canvas.show', 'commandId': str(uuid4()), 'projectId': pid, 'payload': {'item': {
        'id': str(uuid4()), 'projectId': pid, 'kind': 'text', 'title': 'Writing', 'binding': {'role': 'empty'}}}}
    with ThreadPoolExecutor() as pool:
        publication = pool.submit(client.post, project + '/commands', json=command)
        try:
            assert journaled.wait(5)
            response = client.get(path)
            assert response.status_code == 200, response.text
            assert response.json() == saved
            assert client.get(path + '/conversations').json()['activeId'] == saved['conversationId']
            draft_saved = client.put(path + '/draft', json={'draft': 'Concurrent edit'})
            assert draft_saved.status_code == 200 and draft_saved.json()['draft'] == 'Concurrent edit'
        finally:
            resume.set()
        assert publication.result(timeout=5).json()['status'] == 'applied'
    assert client.get(path).json() == draft_saved.json()


def check_http_session_close_serializes_with_draft_save(assistant, monkeypatch):
    client, path, _ = assistant
    session = client.headers['X-OpenDirector-Session']
    saved = client.put(path + '/draft', json={'draft': 'Before close'}).json()

    orig_read_json = disk_store.read_json
    released = False

    def close_on_read(file):
        nonlocal released
        data = orig_read_json(file)
        if not released and file.parent.name == 'conversations':
            released = True
            assert client.delete('/api/creation/sessions/' + session).status_code == 200
        return data

    monkeypatch.setattr(disk_store, 'read_json', close_on_read)
    rejected = client.put(path + '/draft', json={'draft': 'Stale after close'})
    assert released is True
    assert rejected.status_code == 409
    assert client.get(path).json() == saved

    monkeypatch.setattr(disk_store, 'read_json', orig_read_json)
    project = path.removesuffix('/assistant')
    assert client.post(project + '/open').status_code == 200

    writing, finish_write = threading.Event(), threading.Event()
    replace = local_projects._replace_json

    def pause_replace(temporary, path):
        if path.parent.parent.name == 'drafts':
            writing.set()
            assert finish_write.wait(10)
        replace(temporary, path)

    monkeypatch.setattr(local_projects, '_replace_json', pause_replace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        draft_future = pool.submit(client.put, path + '/draft', json={'draft': 'Committed before close'})
        try:
            assert writing.wait(5)
            close_future = pool.submit(client.delete, '/api/creation/sessions/' + session)
            with pytest.raises(TimeoutError):
                close_future.result(timeout=0.15)
        finally:
            finish_write.set()
        draft_response = draft_future.result(timeout=5)
        close_response = close_future.result(timeout=5)

    assert draft_response.status_code == 200
    assert close_response.status_code == 200
    assert client.get(path).json()['draft'] == 'Committed before close'



def test_timeline_edit_finishes_in_its_original_conversation_after_switching_projects(tmp_path_factory):
    for lease_state in ['current', 'expired', 'swept']:
        tmp_path = tmp_path_factory.mktemp('case')
        with pytest.MonkeyPatch.context() as monkeypatch:
            with make_assistant_case(tmp_path, monkeypatch) as assistant:
                check_timeline_edit_finishes_in_its_original_conversation_after_switching_projects(assistant, monkeypatch, tmp_path, lease_state)


def check_timeline_edit_finishes_in_its_original_conversation_after_switching_projects(assistant, monkeypatch, tmp_path, lease_state):
    client, path, _ = assistant
    project = path.removesuffix('/assistant')
    pid = project.rsplit('/', 1)[1]
    origin = client.get(path).json()['conversationId']
    other_id, editor_id, turn, follow_up = (str(uuid4()) for _ in range(4))
    other = f'/api/creation/projects/{other_id}'
    created = client.post(other + '/commands', json={'type': 'project.create', 'projectId': other_id,
        'commandId': str(uuid4()), 'payload': {'name': 'Other project'}}).json()
    assert created['status'] == 'applied', created
    assert client.post(project + '/open').status_code == 200
    document = {'id': editor_id, 'projectId': pid, 'kind': 'timeline', 'data': {
        'fps': 24, 'width': 128, 'height': 96, 'tracks': [{'id': 'v', 'kind': 'visual', 'title': 'Visual'}]}}
    created = client.post(project + '/commands', json={'type': 'editor.create', 'projectId': pid,
        'commandId': str(uuid4()), 'payload': {'document': document}}).json()
    assert created['status'] == 'applied', created

    resume = threading.Event()
    sessions = []
    async def edit(self, run, gateway):
        sessions.append(run.session)
        if str(run.turn_id) == follow_up:
            assert run.messages[-1]['content'] == 'Write the note'
            yield {'type': 'tool', 'id': 'note', 'name': 'execute_command', 'status': 'running'}
            result = await gateway.call('note', 'execute_command', {'type': 'asset.writeText',
                'payload': {'name': 'note.md', 'text': 'Follow-up'}})
            assert result.value.get('status') == 'applied', result
            yield {'type': 'tool', 'id': 'note', 'name': 'execute_command', 'status': 'complete'}
            yield {'type': 'delta', 'text': 'Note ready'}
            return
        assert str(run.turn_id) == turn
        yield {'type': 'delta', 'text': 'Editing'}
        assert await asyncio.to_thread(resume.wait, 10)
        yield {'type': 'tool', 'id': 'cut', 'name': 'execute_command', 'status': 'running'}
        result = await gateway.call('cut', 'execute_command', {'type': 'editor.save',
            'expectedVersions': [{'objectType': 'editor_document', 'id': editor_id, 'revision': 1}],
            'payload': {'document': {**document, 'revision': 1, 'data': {**document['data'], 'fps': 30}}}})
        assert result.value.get('status') == 'applied', result
        yield {'type': 'tool', 'id': 'cut', 'name': 'execute_command', 'status': 'complete'}
        yield {'type': 'delta', 'text': ' complete'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', runtime_stream)
    monkeypatch.setattr(NativeRuntime, 'stream', edit)
    monkeypatch.setattr(LocalProjects, 'LEASE_SECONDS', 1.5)
    store = LocalProjects(tmp_path)
    def agent_lease():
        with store.transaction() as db:
            return db.execute('SELECT project_id, expires FROM sessions WHERE id=?',
                              (store.agent_session_key(sessions[0]),)).fetchone()

    disconnect_turn(client, path, turn, conversation_id=origin)
    try:
        queued = client.post(path + '/messages', json={'id': follow_up, 'runtime': 'default',
            'conversationId': origin, 'text': 'Write the note', 'modelId': str(uuid4())})
        assert queued.status_code == 202 and queued.json()['turnId'] == turn, queued.text
        initial = agent_lease()
        assert initial[0] == pid
        assert client.post(other + '/open').status_code == 200
        other_chat = client.get(other + '/assistant').json()
        assert other_chat['conversationId'] != origin
        assert not other_chat['messages']
        late = client.post(path + '/messages', json={'id': str(uuid4()), 'runtime': 'default',
            'conversationId': origin, 'text': 'No longer editing this project'})
        assert late.status_code == 409 and late.json()['code'] == 'session_expired'
        if lease_state != 'current':
            with store.transaction() as db:
                statement = 'UPDATE sessions SET expires=0 WHERE id=?' if lease_state == 'expired' else 'DELETE FROM sessions WHERE id=?'
                db.execute(statement, (store.agent_session_key(sessions[0]),))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            renewed = agent_lease()
            if renewed and renewed[1] > initial[1]:
                break
            time.sleep(0.02)
        assert renewed and renewed[1] > initial[1], 'the source project lease must recover while the browser is away'
    finally:
        resume.set()
    settled = client.get(path + f'/turns/{turn}/events')
    assert settled.status_code in (200, 404), settled.text
    if settled.status_code == 200:
        assert frames(settled)[-1]['error'] is None
    assert agent_lease() is None
    assert client.get(other + '/assistant').json() == other_chat
    snapshot = client.get(project).json()
    edited, = snapshot['editorDocuments']
    assert (edited['id'], edited['revision'], edited['data']['fps']) == (editor_id, 2, 30)
    user, reply, queued, note = client.get(path).json()['messages']
    assert [user['id'], queued['id']] == [turn, follow_up]
    assert [reply['id'], note['id']] == [str(uuid5(UUID(key), 'assistant')) for key in (turn, follow_up)]
    assert reply['status'] == 'complete' and reply['text'] == 'Editing complete'
    assert note['status'] == 'complete' and note['text'] == 'Note ready'
    assert 'publishedAssets' not in reply and 'publishedTimelines' not in note
    timeline = reply['publishedTimelines']
    assert timeline['projectId'] == pid and timeline['eventCursor'] < snapshot['eventCursor']
    assert timeline['timelines'] == [{'editorId': editor_id, 'revision': 2, 'itemId': None, 'title': ''}]
    asset, = snapshot['assets']
    assert asset['provenance']['agentRunId'] == follow_up
    assert note['publishedAssets'] == {'projectId': pid, 'eventCursor': snapshot['eventCursor'],
        'assets': [{key: asset[key] for key in ('id', 'name', 'fingerprint')}]}
    trace = client.get(f'{path}/conversations/{origin}/trace').json()['turns']
    assert [entry['id'] for entry in trace] == [turn, follow_up]
    for entry, message in zip(trace, [reply, note], strict=True):
        assert message['startedAt'] and message['finishedAt'] and message['durationMs'] >= 0
        assert all(entry[key] == message[key] for key in ('startedAt', 'finishedAt', 'durationMs'))
    assert len(set(sessions)) == 2
    with store.transaction() as db:
        assert db.execute('SELECT 1 FROM sessions WHERE project_id=?', (pid,)).fetchone() is None
    for key, call_id in [(turn, 'cut'), (follow_up, 'note')]:
        ledger = json.loads(next(tmp_path.glob(f'**/agent-runs/timing/{key}.json')).read_text(encoding='utf-8'))
        assert ledger['summary']['calls'] == ledger['summary']['measured'] == 1
        assert ledger['calls'][0]['id'] == call_id and ledger['calls'][0]['status'] == 'complete'
    assert client.post(project + '/open').status_code == 200
    assert client.post(path + '/conversations', json={'id': str(uuid4())}).json()['messages'] == []
    for key in (turn, follow_up):
        assert client.get(path + f'/traces/{key}/conversation').json() == {'conversationId': origin}
    assert client.post(path + f'/conversations/{origin}/activate').json()['messages'] == [user, reply, queued, note]


def test_timeline_reply_uses_committed_tool_versions_and_survives_reopening(assistant, monkeypatch):
    from opendirector.agent.gateway import ToolGateway
    client, path, _ = assistant
    cid = client.get(path).json()['conversationId']
    editor_id, item_id = str(uuid4()), str(uuid4())

    async def make_timeline(self, run):
        gateway = ToolGateway(self.business, run)
        document = {'id': editor_id, 'projectId': str(run.project_id), 'kind': 'timeline',
                    'data': {'fps': 24, 'width': 128, 'height': 96, 'tracks': [{'id': 'v', 'kind': 'visual', 'title': 'Visual'}]}}
        command = {'type': 'creation.batch', 'expectedVersions': [], 'payload': {'operations': [
            {'type': 'editor.create', 'payload': {'document': document}},
            {'type': 'canvas.show', 'payload': {'item': {'id': item_id, 'projectId': str(run.project_id),
                'kind': 'timeline', 'title': 'Cut', 'binding': {'role': 'editor',
                'objectRef': {'id': editor_id, 'kind': 'timeline'}}}}},
        ]}}
        try:
            for _ in range(2):
                outcome = await gateway.call('make-cut', 'execute_command', command)
                assert outcome.value.get('status') == 'applied', outcome
            # Another call with stale expectations cannot replace the committed revision.
            stale = {'type': 'editor.save', 'payload': {'document': {**document, 'revision': 9}},
                     'expectedVersions': [{'objectType': 'editor_document', 'id': editor_id, 'revision': 9}]}
            rejected = await gateway.call('stale-cut', 'execute_command', stale)
            assert rejected.value.get('status') == 'rejected', rejected
            yield {'type': 'delta', 'text': 'Cut'}
            raise RuntimeError('interrupted after the commit')
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', make_timeline)
    reply = frames(send(client, path, cid, 'Edit'))[-1]['conversation']['messages'][-1]
    assert reply['text'] == 'Cut'
    assert reply['status'] == 'interrupted'
    assert 'publishedAssets' not in reply
    assert reply['publishedTimelines'] == {
        'projectId': path.split('/')[-2],
        'eventCursor': client.get(path.removesuffix('/assistant')).json()['eventCursor'],
        'timelines': [{'editorId': editor_id, 'itemId': item_id, 'revision': 1, 'title': 'Cut'}],
    }
    async def discuss(self, run):
        yield {'type': 'delta', 'text': editor_id}
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', discuss)
    later = frames(send(client, path, cid, 'Discuss'))[-1]['conversation']['messages']
    assert 'publishedTimelines' not in later[-1]
    assert client.post(path + '/conversations', json={'id': str(uuid4())}).status_code == 200
    reopened = client.post(path + f'/conversations/{cid}/activate').json()
    assert reopened['messages'][1]['publishedTimelines'] == reply['publishedTimelines']


def test_direct_publication_identity_survives_deletion_and_reopening(tmp_path_factory):
    for interrupted in [False, True]:
        tmp_path = tmp_path_factory.mktemp('case')
        with pytest.MonkeyPatch.context() as monkeypatch:
            with make_assistant_case(tmp_path, monkeypatch) as assistant:
                check_direct_publication_identity_survives_deletion_and_reopening(assistant, monkeypatch, interrupted)


def check_direct_publication_identity_survives_deletion_and_reopening(assistant, monkeypatch, interrupted):
    client, path, _ = assistant
    project = path.removesuffix('/assistant')
    cid = client.get(path).json()['conversationId']
    async def publish(self, run):
        command = {'type': 'asset.writeText', 'payload': {'name': 'shot.md', 'text': 'wide shot'}}
        for _ in range(2):  # Replaying a tool call must still deliver one immutable output.
            receipt = await self.business.execute(run.project_id, run.turn_id, run.session,
                'write', 'execute_command', command, [], run.config)
            assert receipt['status'] == 'applied'
        yield {'type': 'delta', 'text': 'Written'}
        if interrupted:
            raise RuntimeError('injected failure after publication')
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', publish)
    saved = frames(send(client, path, cid, 'Write'))[-1]['conversation']['messages'][-1]
    snapshot = client.get(project).json()
    asset, = snapshot['assets']
    assert saved['status'] == ('interrupted' if interrupted else 'complete')
    assert saved['publishedAssets'] == {'projectId': snapshot['project']['id'],
        'eventCursor': snapshot['eventCursor'], 'assets': [{key: asset[key] for key in ('id', 'name', 'fingerprint')}]}

    # A different turn can discuss an existing file without delivering it again.
    async def discuss(self, run):
        yield {'type': 'delta', 'text': asset['id']}
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', discuss)
    assert 'publishedAssets' not in frames(send(client, path, cid, 'Discuss'))[-1]['conversation']['messages'][-1]
    assert client.post(path + '/conversations', json={'id': str(uuid4())}).status_code == 200
    payload = {'assetIds': [asset['id']], 'clearHistory': True}
    preview = client.post(project + '/asset-delete-preview', json=payload).json()
    assert preview['canDelete']
    deleted = client.post(project + '/commands', json={'type': 'asset.delete', 'commandId': str(uuid4()),
        'projectId': snapshot['project']['id'], 'payload': {**payload, 'clearHistory': preview['clearsAllUndoRedo']},
        'expectedVersions': [{'objectType': 'asset', 'id': asset['id'], 'revision': asset['revision']}],
        'expectedPreview': preview['fingerprint']}).json()
    assert deleted['status'] == 'applied', deleted
    assert client.get(project).json()['assets'] == []
    reopened = client.post(path + f'/conversations/{cid}/activate').json()
    assert reopened['messages'][1] == saved
    assert client.get(path).json()['messages'] == reopened['messages']


def test_citation_metadata_streams_and_persists_without_changing_raw_text_or_offsets(assistant, monkeypatch, tmp_path):
    client, path, _ = assistant
    source = {'id': 'turn1search0', 'url': 'https://example.test/source', 'title': 'Source'}
    prefix = '🌊结论\ue200cite\ue202turn1'
    suffix = 'search0\ue201'
    async def stream(self, run):
        yield {'type': 'sources', 'sources': [source]}
        yield {'type': 'delta', 'text': prefix}
        yield {'type': 'delta', 'text': suffix}
        yield {'type': 'tool', 'id': 'check', 'name': 'read_project', 'status': 'complete'}
        yield {'type': 'delta', 'text': '\nDone'}
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    cid = client.get(path).json()['conversationId']
    events = frames(send(client, path, cid, 'Search'))
    assert next(event for event in events if event['type'] == 'sources')['sources'] == [source]
    saved = events[-1]['conversation']['messages'][-1]
    assert saved['sources'] == [source]
    assert saved['text'] == prefix + suffix + '\nDone'
    assert saved['tools'][0]['textOffset'] == len(prefix + suffix)
    assert client.get(path).json()['messages'][-1] == saved
    assert conversation_messages(tmp_path)[-1] == saved
    # Archiving and restoring the conversation retains metadata too.
    assert client.post(path + '/conversations', json={'id': str(uuid4())}).status_code == 200
    restored = client.post(path + f'/conversations/{cid}/activate').json()
    assert restored['messages'][-1] == saved

    # A resumed native session can cite an earlier search without running it again.
    async def reuse(self, run):
        yield {'type': 'delta', 'text': 'Again\ue200cite\ue202turn1search0\ue201'}
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', reuse)
    again = frames(send(client, path, cid, 'Continue'))
    assert next(event for event in again if event['type'] == 'sources')['sources'] == [source]
    assert again[-1]['conversation']['messages'][-1]['sources'] == [source]


def test_old_draft_without_image_selection_origin_stays_automatic_until_explicit_pick(assistant):
    client, path, _ = assistant
    value = dict(conversationId=client.get(path).json()['conversationId'], modelSelections={'image': str(uuid4())})
    for fields, expected in [({}, True), ({'automaticImageSelection': False}, False)]:
        client.put(path + '/draft', json={**value, **fields}).raise_for_status()
        saved = client.get(path).json()
        assert saved['automaticImageSelection'] is expected
        assert saved['modelSelections'] == value['modelSelections']


def test_threads_keep_drafts_history_and_independent_context(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_threads_keep_drafts_history_and_independent_context(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_stale_draft_and_stale_turn_cannot_modify_active_thread(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_concurrent_and_archived_replays_cannot_share_a_turn_between_conversations(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_history_identifies_unsent_drafts_and_replays_creation_without_duplicates(assistant)


def check_threads_keep_drafts_history_and_independent_context(assistant):
    client, path, contexts = assistant
    first = client.get(path).json()
    assert first['conversationId']
    assert frames(send(client, path, first['conversationId'], '旧故事'))[-1]['error'] is None
    assert client.put(path + '/draft', json={'conversationId': first['conversationId'],
        'draft': '保留草稿', 'runtime': 'default'}).status_code == 200
    new_id = str(uuid4())
    second = client.post(path + '/conversations', json={'id': new_id}).json()
    assert second['messages'] == [] and second['runtime'] == 'default'
    assert frames(send(client, path, new_id, '新故事'))[-1]['error'] is None
    assert '旧故事' not in json.dumps(contexts[-1], ensure_ascii=False)
    listing = client.get(path + '/conversations').json()
    assert {item['title'] for item in listing['items']} == {'旧故事', '新故事'}
    restored = client.post(path + f"/conversations/{first['conversationId']}/activate").json()
    assert restored['draft'] == '保留草稿' and len(restored['messages']) == 2
    assert client.get(path).json() == restored
    tools = restored['messages'][-1]['tools']
    assert [(item['id'], item['status'], item['textOffset']) for item in tools] == [('a', 'complete', 4), ('b', 'failed', 4)]


def test_create_reuses_an_empty_active_session_instead_of_accumulating(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_create_reuses_an_empty_active_session_instead_of_accumulating(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_empty_current_session_can_be_reused_when_history_is_full(assistant)


def check_create_reuses_an_empty_active_session_instead_of_accumulating(assistant):
    """#246: New conversation is idempotent while the current session is empty."""
    client, path, _ = assistant
    first = client.get(path).json()
    assert first['messages'] == []
    assert first['draft'] == ''
    first_id = first['conversationId']
    again = client.post(path + '/conversations', json={'id': str(uuid4())})
    assert again.status_code == 200, again.text
    assert again.json()['conversationId'] == first_id
    assert again.json()['messages'] == []
    third = client.post(path + '/conversations', json={'id': str(uuid4())})
    assert third.status_code == 200, third.text
    assert third.json()['conversationId'] == first_id
    listing = client.get(path + '/conversations').json()
    assert listing['activeId'] == first_id
    assert listing['items'] == [
        {'id': first_id, 'title': None, 'titleCustom': False, 'messageCount': 0,
         'hasDraft': False},
    ]
    # Whitespace-only draft is still an empty session and must be reused.
    assert client.put(path + '/draft', json={'conversationId': first_id,
        'draft': '   \n\t'}).status_code == 200
    reused = client.post(path + '/conversations', json={'id': str(uuid4())})
    assert reused.status_code == 200
    assert reused.json()['conversationId'] == first_id
    # A real draft is kept and archived when starting a new session.
    assert client.put(path + '/draft', json={'conversationId': first_id,
        'draft': '要保留的草稿'}).status_code == 200
    created = client.post(path + '/conversations', json={'id': str(uuid4())}).json()
    assert created['conversationId'] != first_id
    items = client.get(path + '/conversations').json()['items']
    assert [item['id'] for item in items] == [created['conversationId'], first_id]
    assert items[1]['hasDraft'] is True
    # After a turn, New must still open a distinct session.
    assert frames(send(client, path, created['conversationId'], '正式提问'))[-1]['error'] is None
    next_id = str(uuid4())
    started = client.post(path + '/conversations', json={'id': next_id}).json()
    assert started['conversationId'] == next_id
    assert len(client.get(path + '/conversations').json()['items']) == 3





def test_reused_create_id_stays_bound_after_draft_and_restart(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_reused_create_id_stays_bound_after_draft_and_restart(tmp_path, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_whitespace_only_structured_draft_is_reused(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_non_string_draft_content_text_does_not_500_on_new(assistant)


def check_reused_create_id_stays_bound_after_draft_and_restart(tmp_path, monkeypatch):
    """A create id that resolved to an empty session must replay to that session."""
    from opendirector.infrastructure.model_configs import ModelConfigs
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', lambda self, run: iter(()))
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)
    monkeypatch.setattr(ModelConfigs, 'resolve', lambda *args, include_harness=True: {'id': str(uuid4()), 'modelId': 'test-model'})
    pid = str(uuid4())
    path = f'/api/creation/projects/{pid}/assistant'
    reuse_id = str(uuid4())
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}

    def open_client():
        return TestClient(create_app(LocalProjects(tmp_path)), headers=headers)

    with open_client() as client:
        assert client.post(f'/api/creation/projects/{pid}/commands', json={
            'type': 'project.create', 'projectId': pid, 'commandId': str(uuid4()),
            'payload': {'name': '复用幂等'}}).status_code == 200
        assert client.post(f'/api/creation/projects/{pid}/open').status_code == 200
        first_id = client.get(path).json()['conversationId']
        reused = client.post(path + '/conversations', json={'id': reuse_id})
        assert reused.status_code == 200, reused.text
        assert reused.json()['conversationId'] == first_id
        assert 'reusedCreateIds' not in reused.json()
        assert client.put(path + '/draft', json={'conversationId': first_id,
            'draft': '干预后的草稿'}).status_code == 200
        replayed = client.post(path + '/conversations', json={'id': reuse_id})
        assert replayed.status_code == 200, replayed.text
        assert replayed.json()['conversationId'] == first_id
        assert replayed.json()['draft'] == '干预后的草稿'
        listing = client.get(path + '/conversations').json()
        assert listing['activeId'] == first_id
        assert [item['id'] for item in listing['items']] == [first_id]

    # A new process / app reads the persisted alias after restart.
    with open_client() as client:
        restarted = client.post(path + '/conversations', json={'id': reuse_id})
        assert restarted.status_code == 200, restarted.text
        assert restarted.json()['conversationId'] == first_id
        assert restarted.json()['draft'] == '干预后的草稿'
        assert len(client.get(path + '/conversations').json()['items']) == 1
        other = client.post(path + '/conversations', json={'id': str(uuid4())}).json()
        assert other['conversationId'] != first_id
        # Replaying the bound id still activates the original session, not a third one.
        back = client.post(path + '/conversations', json={'id': reuse_id}).json()
        assert back['conversationId'] == first_id
        assert back['draft'] == '干预后的草稿'
        assert [item['id'] for item in client.get(path + '/conversations').json()['items']] == [
            first_id, other['conversationId']]


def check_whitespace_only_structured_draft_is_reused(assistant):
    """HTTP clients that persist blank text-only draftContent must not accumulate sessions."""
    client, path, _ = assistant
    first_id = client.get(path).json()['conversationId']
    payload = {'conversationId': first_id, 'draft': '  \n',
               'draftContent': [{'type': 'text', 'text': '  \n'}]}
    assert client.put(path + '/draft', json=payload).status_code == 200
    created = client.post(path + '/conversations', json={'id': str(uuid4())})
    assert created.status_code == 200, created.text
    assert created.json()['conversationId'] == first_id
    assert len(client.get(path + '/conversations').json()['items']) == 1
    # A reference or skill part is real unsent content and must be archived.
    assert client.put(path + '/draft', json={'conversationId': first_id, 'draft': '  ',
        'draftContent': [{'type': 'text', 'text': '  '},
                         {'type': 'reference', 'assetId': 'a', 'name': 'clip'}]}).status_code == 200
    started = client.post(path + '/conversations', json={'id': str(uuid4())}).json()
    assert started['conversationId'] != first_id
    items = client.get(path + '/conversations').json()['items']
    assert [item['id'] for item in items] == [started['conversationId'], first_id]


def check_non_string_draft_content_text_does_not_500_on_new(assistant):
    """Accepted non-string text parts must not crash New or be treated as blank."""
    client, path, _ = assistant
    for value in (123, True, {'x': 1}):
        current_id = client.get(path).json()['conversationId']
        saved = client.put(path + '/draft', json={
            'conversationId': current_id, 'draft': '',
            'draftContent': [{'type': 'text', 'text': value}],
        })
        assert saved.status_code == 200, saved.text
        new_id = str(uuid4())
        created = client.post(path + '/conversations', json={'id': new_id})
        assert created.status_code == 200, created.text
        assert created.json()['conversationId'] == new_id
        listing = client.get(path + '/conversations').json()
        assert listing['activeId'] == new_id
        assert current_id in {item['id'] for item in listing['items']}


def check_empty_current_session_can_be_reused_when_history_is_full(assistant):

    client, path, _ = assistant
    current_id = client.get(path).json()['conversationId']
    for index in range(99):
        assert client.put(path + '/draft', json={'conversationId': current_id,
            'draft': f'归档草稿{index}'}).status_code == 200
        created = client.post(path + '/conversations', json={'id': str(uuid4())})
        assert created.status_code == 200, created.text
        current_id = created.json()['conversationId']
    listing = client.get(path + '/conversations').json()
    assert len(listing['items']) == 100
    assert listing['activeId'] == current_id
    reused = client.post(path + '/conversations', json={'id': str(uuid4())})
    assert reused.status_code == 200, reused.text
    assert reused.json()['conversationId'] == current_id
    assert len(client.get(path + '/conversations').json()['items']) == 100
    assert client.put(path + '/draft', json={'conversationId': current_id,
        'draft': '继续开'}).status_code == 200
    beyond = client.post(path + '/conversations', json={'id': str(uuid4())})
    assert beyond.status_code == 200, beyond.text
    assert beyond.json()['conversationId'] != current_id
    assert len(client.get(path + '/conversations').json()['items']) == 101


def test_conversation_is_empty_ignores_runtime_settings():
    base = {'messages': [], 'draft': '  ', 'assets': [], 'skills': [],
            'thinking': 'high', 'runtime': 'default', 'modelSelections': {'agent': 'x'}}
    assert agent.conversation_is_empty(base)
    assert not agent.conversation_is_empty({**base, 'messages': [{'role': 'user', 'text': 'hi'}]})
    assert not agent.conversation_is_empty({**base, 'draft': '还没发送'})
    assert not agent.conversation_is_empty({**base, 'assets': [{'id': 'a'}]})
    assert not agent.conversation_is_empty({**base, 'skills': ['s']})
    assert not agent.conversation_is_empty({**base, 'draftContent': [{'type': 'text', 'text': '引用'}]})
    assert agent.conversation_is_empty({**base, 'draftContent': [{'type': 'text', 'text': '  \n'}]})
    assert agent.conversation_is_empty({**base, 'draftContent': []})
    assert not agent.conversation_is_empty({**base, 'draftContent': [
        {'type': 'text', 'text': '  '}, {'type': 'skill', 'name': 'lookup'}]})
    assert not agent.draft_content_is_empty([{'type': 'text', 'text': 123}])
    assert not agent.draft_content_is_empty([{'type': 'text', 'text': True}])
    assert not agent.draft_content_is_empty([{'type': 'text', 'text': {'x': 1}}])
    assert not agent.conversation_is_empty({**base, 'draftContent': [{'type': 'text', 'text': 123}]})
    assert not agent.conversation_is_empty({**base, 'draftContent': [{'type': 'text', 'text': True}]})
    assert not agent.conversation_is_empty({**base, 'draftContent': [{'type': 'text', 'text': {'x': 1}}]})
def test_saved_citations_load_trace_sources_on_read_without_rewriting_conversation(assistant, tmp_path):
    client, path, _ = assistant
    cid = client.get(path).json()['conversationId']
    frames(send(client, path, cid, 'Search'))
    disk = conversation_file(tmp_path)
    messages = stream_messages(disk)
    turn = messages[0]['id']
    reply = messages[-1]
    reply.pop('sources')
    reply.update(runtime='codex', text='Result\ue200cite\ue202turn1search0\ue201')
    append_stream_block(disk, {'v': 1, 'type': 'patch',
                               'updates': [{'id': reply['id'], 'message': reply}]})
    source = {'id': 'turn1search0', 'url': 'https://example.test/source', 'title': 'Source'}
    trace = {'native': {'type': 'item.completed', 'item': {'type': 'mcp_tool_call',
        'tool': 'search_service.web_run', 'status': 'completed', 'result': {
            '_meta': {'raw_messages': [{'content': {'ref_id': source['id'], 'url': source['url'], 'title': source['title']}}]}}}}}
    (conversation_dir(tmp_path).parent / f'{turn}.codex.jsonl').write_text(json.dumps(trace), encoding='utf-8')
    original = disk.read_bytes()
    loaded = client.get(path).json()['messages'][-1]
    assert loaded['sources'] == [source] and loaded['text'] == reply['text']
    assert disk.read_bytes() == original
    # Activating the already active conversation uses the same projection.
    assert client.post(path + f'/conversations/{cid}/activate').json()['messages'][-1] == loaded
    assert disk.read_bytes() == original


def check_stale_draft_and_stale_turn_cannot_modify_active_thread(assistant):
    client, path, contexts = assistant
    old_id = client.get(path).json()['conversationId']
    # The first session must have content; an empty current session is reused, not archived.
    assert client.put(path + '/draft', json={'conversationId': old_id, 'draft': '先留着'}).status_code == 200
    new_id = str(uuid4())
    created = client.post(path + '/conversations', json={'id': new_id})
    assert created.status_code == 200, created.text
    assert created.json()['conversationId'] == new_id
    for old in ({'conversationId': old_id}, {}):
        assert client.put(path + '/draft', json={**old, 'draft': '旧草稿'}).status_code == 409
    result = frames(send(client, path, old_id, '迟到的消息'))[-1]
    assert result['error'] and result['conversation'] is None
    assert not contexts
    current = client.get(path).json()
    assert current['conversationId'] == new_id and current['messages'] == []
    assert client.post(path + f'/conversations/{uuid4()}/activate').status_code == 404
    assert client.post(path + '/conversations', json={'id': str(uuid4())},
        headers={'X-OpenDirector-Session': str(uuid4())}).status_code == 409


def check_concurrent_and_archived_replays_cannot_share_a_turn_between_conversations(assistant):
    client, path, contexts = assistant
    first = client.get(path).json()['conversationId']
    turn = {'id': str(uuid4()), 'conversationId': first, 'runtime': 'default', 'text': 'One output'}
    ready = threading.Barrier(2)
    def submit():
        ready.wait(timeout=10)
        return client.post(path + '/turns', json=turn)
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(submit) for _ in range(2)]
        replies = [request.result(timeout=20) for request in requests]
    assert sum(reply.status_code == 200 and frames(reply)[-1]['error'] is None for reply in replies) == 1
    assert len(contexts) == 1
    original = client.get(path).json()['messages']
    assert len(original) == 2 and original[0]['id'] == turn['id']

    second = client.post(path + '/conversations', json={'id': str(uuid4())}).json()['conversationId']
    replay = frames(client.post(path + '/turns', json={**turn, 'conversationId': second}))[-1]
    assert replay['error'] and replay['conversation'] is None
    assert client.post(path + '/messages', json={**turn, 'conversationId': second}).status_code == 409
    assert len(contexts) == 1 and client.get(path).json()['messages'] == []
    assert client.post(path + f'/conversations/{first}/activate').json()['messages'] == original


def check_history_identifies_unsent_drafts_and_replays_creation_without_duplicates(assistant):
    client, path, _ = assistant
    first = client.get(path).json()['conversationId']
    assert client.put(path + '/draft', json={'conversationId': first,
        'draft': '海边短片草稿\n第二行', 'thinking': 'high'}).status_code == 200
    second = str(uuid4())
    created = client.post(path + '/conversations', json={'id': second}).json()
    assert created['draft'] == '' and created['thinking'] == 'high'
    assert client.post(path + '/conversations', json={'id': second}).json() == created
    items = client.get(path + '/conversations').json()['items']
    assert items == [
        {'id': second, 'title': None, 'titleCustom': False, 'messageCount': 0,
         'hasDraft': False},
        {'id': first, 'title': '海边短片草稿', 'titleCustom': False, 'messageCount': 0,
         'hasDraft': True},
    ]
    restored = client.post(path + f'/conversations/{first}/activate').json()
    assert restored['draft'] == '海边短片草稿\n第二行'


def test_concurrent_turns_are_scoped_to_their_conversation(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_concurrent_turns_are_scoped_to_their_conversation(assistant, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_inline_skill_position_survives_conversation_switch(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_image_reference_reaches_runtime_with_media_metadata(assistant)


def check_concurrent_turns_are_scoped_to_their_conversation(assistant, monkeypatch):
    client, path, _ = assistant
    started, second, release = threading.Event(), threading.Event(), threading.Event()
    old_id = client.get(path).json()['conversationId']
    new_id = str(uuid4())

    async def stream(self, run):
        original = str(run.conversation_id) == old_id
        if original:
            store = self.business.decisions
            store.begin_task(run.project_id, run.conversation_id, run.turn_id,
                             mode='ask', runtime='codex', referenced_asset_ids=[])
        (started if original else second).set()
        await asyncio.to_thread(release.wait, 10)
        if original:
            plan = store.save_plan(run.project_id, run.turn_id, UpdatePlanInput(summary='Background'))
            assert plan['task']['conversationId'] == old_id
            answer = store.record_question(run.project_id, run.turn_id, 'duration', AskUserInput(questions=[{
                'id': 'duration', 'question': 'Duration?', 'options': [
                    {'id': '8s', 'label': '8s (recommended)', 'impact': 'standard'},
                    {'id': '5s', 'label': '5s', 'impact': 'fast'},
                ],
            }]))
            assert answer['decision']['conversationId'] == old_id
        yield {'type': 'delta', 'text': str(run.conversation_id)}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(send, client, path, old_id, 'first')
        try:
            assert started.wait(5)
            assert client.post(path + '/conversations', json={'id': new_id}).status_code == 200
            other = pool.submit(send, client, path, new_id, 'second')
            assert second.wait(5)
            active = client.app.state.event_hub.snapshot_assistant_runs(path.split('/')[-2])['active']
            assert {item['conversationId'] for item in active} == {old_id, new_id}
            first = client.get(path + f'/conversations/{old_id}').json()
            turn = first['activeTurnId']
            assert client.get(path).json()['activeTurnId'] != turn
            assert client.post(path + f'/turns/{turn}/stop?conversationId={new_id}').status_code == 404
            assert client.get(path + f'/turns/{turn}/events?conversationId={new_id}').status_code == 404
            assert client.put(path + '/draft', json={'conversationId': new_id, 'draft': 'keep'}).status_code == 200
        finally:
            release.set()
        for future, cid in [(pending, old_id), (other, new_id)]:
            result = frames(future.result())[-1]
            assert result['error'] is None
            assert result['conversation']['messages'][-1]['text'] == cid
    assert client.get(path).json()['draft'] == 'keep'
    assert client.get(path + f'/conversations/{old_id}').json()['draft'] == ''


def check_inline_skill_position_survives_conversation_switch(assistant):
    client, path, _ = assistant
    original = client.get(path).json()
    content = [{'type': 'text', 'text': '先保留这段 '}, {'type': 'skill', 'name': 'character-replacement'}, {'type': 'text', 'text': ' 再补充说明'}]
    response = client.put(path + '/draft', json={'conversationId': original['conversationId'],
        'draft': '先保留这段 /character-replacement 再补充说明', 'draftContent': content,
        'skills': ['character-replacement']})
    assert response.status_code == 200
    assert client.post(path + '/conversations', json={'id': str(uuid4())}).status_code == 200
    restored = client.post(path + f"/conversations/{original['conversationId']}/activate").json()
    assert restored['draftContent'] == content
    assert restored['skills'] == ['character-replacement']


def check_image_reference_reaches_runtime_with_media_metadata(assistant):
    from io import BytesIO
    from PIL import Image

    client, path, contexts = assistant
    base = path.removesuffix('/assistant')
    handle = str(uuid4())
    image = BytesIO()
    Image.new('RGB', (13, 7), 'purple').save(image, format='PNG')
    uploaded = client.put(base + '/uploads/' + handle, content=image.getvalue(),
        headers={'X-Asset-Name': 'portrait.png'})
    assert uploaded.status_code == 200, uploaded.text
    imported = client.post(base + '/commands', json={'type': 'asset.import',
        'commandId': str(uuid4()), 'projectId': base.rsplit('/', 1)[-1],
        'payload': {'uploadHandle': handle, 'name': 'portrait.png', 'expectedKind': 'image'}})
    assert imported.status_code == 200, imported.text
    asset_id = imported.json()['changed'][0]['id']
    response = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'text': '使用这张人物参考', 'assets': [asset_id]})
    assert response.status_code == 200, response.text
    assert frames(response)[-1]['error'] is None
    message = client.get(path).json()['messages'][0]
    assert message['assets'][0]['type'] == 'image/png'
    prompt = contexts[-1][-1]['content']
    assert asset_id in prompt and 'portrait.png' in prompt
    assert '"width": 13' in prompt and '"height": 7' in prompt
    assert 'not visual observations' in prompt
    references = json.loads(prompt.split('Referenced project assets: ', 1)[1].split('\n', 1)[0])
    assert Path(references[0]['path']).is_absolute()
    assert Path(references[0]['path']).read_bytes() == image.getvalue()
    conversation_id = client.get(path).json()['conversationId']
    assert frames(send(client, path, conversation_id, '继续使用刚才的参考'))[-1]['error'] is None
    assert contexts[-1][0]['content'].split('\nReferenced project assets: ', 1)[1].split('\n', 1)[0] == json.dumps(references, ensure_ascii=False)


@pytest.mark.parametrize('failure', ['timeout', 'nonzero', 'still_running', 'bridge_open'])
def test_windows_stop_bounds_failed_taskkill(assistant, monkeypatch, tmp_path, failure):
    import os
    import subprocess
    import sys
    from opendirector.agent import native, process

    client, path, _ = assistant
    started = threading.Event()
    put = agent.RunEvents.put
    def observe(self, event):
        put(self, event)
        if event.get('type') == 'delta':
            started.set()

    script = tmp_path / 'stalled.py'
    script.write_text("""import os, socket, sys, time
if len(sys.argv) > 1:
    if 'OPENDIRECTOR_AGENT_PORT' in os.environ:
        bridge = socket.create_connection(('127.0.0.1', int(os.environ['OPENDIRECTOR_AGENT_PORT'])))
    else:
        bridge = socket.socket(socket.AF_UNIX)
        bridge.connect(sys.argv[1])
    bridge.sendall(b'{')
sys.stdin.read()
print('{"type":"assistant","message":{"content":[{"type":"text","text":"partial"}]}}', flush=True)
time.sleep(6)
""", encoding='utf-8')
    signals = []
    original_run = subprocess.run
    def taskkill(args, **kwargs):
        if args[0] != 'taskkill':
            return original_run(args, **kwargs)
        signals.append(args)
        if failure == 'timeout':
            raise subprocess.TimeoutExpired(args, kwargs['timeout'])
        if failure == 'still_running':
            time.sleep(0.2)
        result = subprocess.CompletedProcess(args, 1 if failure == 'nonzero' else 0)
        if kwargs.get('check'):
            result.check_returncode()
        return result

    def command(runtime, work, endpoint, *args, bridge_env, **kwargs):
        argv = [sys.executable, str(script)]
        if failure == 'bridge_open':
            argv.append(endpoint)
        return argv, {**os.environ, **(bridge_env or {})}

    with monkeypatch.context() as patch, ThreadPoolExecutor() as pool:
        patch.setattr(agent.AgentRuntimes, 'stream', runtime_stream)
        patch.setattr(agent.RunEvents, 'put', observe)
        patch.setattr(native, 'command', command)
        patch.setattr(process, 'WINDOWS', True)
        patch.setattr(subprocess, 'run', taskkill)
        cid = client.get(path).json()['conversationId']
        turn_id = str(uuid4())
        pending = pool.submit(client.post, path + '/turns', headers={'Accept-Language': 'en-US'},
            json={'id': turn_id, 'runtime': 'claude', 'text': 'wait', 'conversationId': cid})
        assert started.wait(5)
        before = time.monotonic()
        stop = client.post(path + f'/turns/{turn_id}/stop?conversationId={cid}')
        assert stop.status_code == 200 and stop.json()['ok']
        assert time.monotonic() - before < 1.5
        if failure == 'still_running':
            assert stop.json()['pending']
        end = frames(pending.result(timeout=3))[-1]
        assert end['type'] == 'end' and 'may still be running' in end['error']
        assert [('/T' in cmd, '/F' in cmd) for cmd in signals] == [(True, False), (True, True)]
    saved = client.get(path, headers={'Accept-Language': 'en-US'}).json()
    assert not saved.get('activeTurnId')
    reply = saved['messages'][-1]
    assert reply['status'] == 'interrupted' and reply['text'] == 'partial'
    assert reply['errorCode'] == 'agent_cli_cleanup_failed' and reply['error'] == end['error']
    assert frames(send(client, path, cid, 'continue'))[-1]['conversation']['messages'][-1]['status'] == 'complete'


def test_stop_releases_project_after_saving_partial_reply(assistant, monkeypatch, tmp_path):
    client, path, _ = assistant
    started = threading.Event()
    sessions = []
    async def stream(self, run):
        sessions.append(run.session)
        yield {'type': 'delta', 'text': '保留部分回复'}
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    turn_id = str(uuid4())
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(client.post, path + '/turns', json={
            'id': turn_id, 'runtime': 'default', 'text': '等待'})
        assert started.wait(5)
        before = time.monotonic()
        stopped = client.post(path + f'/turns/{turn_id}/stop')
        assert stopped.status_code == 200 and not stopped.json()['pending']
        assert pending.result(timeout=5).status_code == 200
        assert time.monotonic() - before < 1
    saved = client.get(path).json()['messages'][-1]
    assert saved['status'] == 'stopped'
    assert saved['text'] == '保留部分回复'
    store = LocalProjects(tmp_path)
    with store.transaction() as db:
        assert db.execute('SELECT 1 FROM sessions WHERE id=?',
                          (store.agent_session_key(sessions[0]),)).fetchone() is None
    assert client.post(path + '/conversations', json={'id': str(uuid4())}).status_code == 200
    async def finished(self, run):
        yield {'type': 'delta', 'text': '新回复'}
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', finished)
    reply = send(client, path, client.get(path).json()['conversationId'], '继续')
    assert frames(reply)[-1]['conversation']['messages'][-1]['text'] == '新回复'


def test_sse_disconnect_keeps_the_run_and_a_new_stream_resumes_it(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_sse_disconnect_keeps_the_run_and_a_new_stream_resumes_it(assistant, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_explicit_stop_after_disconnect_still_stops_the_run(assistant, monkeypatch)


def check_sse_disconnect_keeps_the_run_and_a_new_stream_resumes_it(assistant, monkeypatch):
    """#81: leaving the project closes the stream but must not stop the Agent."""
    client, path, _ = assistant
    release, attached = threading.Event(), threading.Event()
    source = {'id': 'turn1search0', 'url': 'https://example.test/source', 'title': 'Source'}
    async def stream(self, run):
        yield {'type': 'sources', 'sources': [source]}
        yield {'type': 'delta', 'text': '断线前的回复'}
        await asyncio.to_thread(release.wait, 10)
        yield {'type': 'delta', 'text': '，返回后完成'}
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    follow, calls = agent.RunEvents.follow, []
    async def counted(self, after=0, **kwargs):
        calls.append(self)
        if len(calls) > 1:
            attached.set()
        async for item in follow(self, after, **kwargs):
            yield item
    monkeypatch.setattr(agent.RunEvents, 'follow', counted)
    turn_id = str(uuid4())
    disconnect_turn(client, path, turn_id)

    current = client.get(path).json()
    assert current['activeTurnId'] == turn_id
    assert current['messages'][-1]['status'] == 'streaming'
    assert client.post(path + '/conversations', json={'id': str(uuid4())}).status_code == 200
    assert 'activeTurnId' not in client.get(path).json()
    assert client.post(path + f"/conversations/{current['conversationId']}/activate").json()['activeTurnId'] == turn_id
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(client.get, path + f'/turns/{turn_id}/events')
        try:
            assert attached.wait(5)
        finally:
            release.set()
        events = frames(pending.result(timeout=10))
    assert events[0]['type'] == 'start'
    assert next(event for event in events if event['type'] == 'sources')['sources'] == [source]
    assert [item['text'] for item in events if item['type'] == 'delta'] == ['断线前的回复', '，返回后完成']
    saved = events[-1]['conversation']['messages'][-1]
    assert saved['sources'] == [source]
    assert events[-1]['type'] == 'end' and events[-1]['error'] is None
    assert saved['status'] == 'complete' and saved['text'] == '断线前的回复，返回后完成'
    assert 'activeTurnId' not in client.get(path).json()
    assert client.get(path + f'/turns/{turn_id}/events').status_code == 404
    assert client.post(path + '/conversations', json={'id': str(uuid4())}).status_code == 200


def check_explicit_stop_after_disconnect_still_stops_the_run(assistant, monkeypatch):
    client, path, _ = assistant
    async def stream(self, run):
        yield {'type': 'delta', 'text': '断线前的回复'}
        await asyncio.Event().wait()
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    turn_id = str(uuid4())
    disconnect_turn(client, path, turn_id)
    assert client.get(path).json()['activeTurnId'] == turn_id
    assert client.post(path + f'/turns/{turn_id}/stop').status_code == 200
    current = client.get(path).json()
    assert 'activeTurnId' not in current
    assert current['messages'][-1]['status'] == 'stopped'
    assert current['messages'][-1]['text'] == '断线前的回复'
    assert client.post(path + '/conversations', json={'id': str(uuid4())}).status_code == 200


def disconnect_turn(client, path, turn_id, *, conversation_id=None):
    """Start a turn over raw ASGI and close the stream after its first delta."""
    async def disconnect():
        disconnected = asyncio.Event()
        body = json.dumps({'id': turn_id, 'runtime': 'default', 'text': '断线测试',
                           'conversationId': conversation_id}).encode()
        requested = False
        async def receive():
            nonlocal requested
            if not requested:
                requested = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            await disconnected.wait()
            return {'type': 'http.disconnect'}
        async def send_event(message):
            if message['type'] == 'http.response.body' and b'"type": "delta"' in message.get('body', b''):
                disconnected.set()
        url = path + '/turns'
        scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'},
            'http_version': '1.1', 'scheme': 'http', 'method': 'POST', 'root_path': '',
            'path': url, 'raw_path': url.encode(), 'query_string': b'',
            'headers': [(key.lower().encode(), value.encode()) for key, value in client.headers.items()]
                + [(b'content-type', b'application/json'), (b'content-length', str(len(body)).encode())],
            'server': ('testserver', 80), 'client': ('testclient', 50000)}
        await asyncio.wait_for(client.app(scope, receive, send_event), 5)
        assert disconnected.is_set()
    client.portal.call(disconnect)


def test_plain_request_reaches_each_runtime_without_delivery_instructions(tmp_path_factory):
    for language, text in [('zh-CN', '你好'), ('en-US', 'hello')]:
        for runtime in ['default', 'opencode', 'codex', 'claude', 'jiuwenswarm', 'deepseek']:
            tmp_path = tmp_path_factory.mktemp('case')
            with pytest.MonkeyPatch.context() as monkeypatch:
                with make_assistant_case(tmp_path, monkeypatch) as assistant:
                    client, path, contexts = assistant
                    conversation_id = client.get(path).json()['conversationId']
                    response = client.post(path + '/turns', headers={'Accept-Language': language}, json={
                        'id': str(uuid4()), 'runtime': runtime, 'conversationId': conversation_id, 'text': text,
                    })
                    assert frames(response)[-1]['error'] is None
                    # Shared behavioral guidance belongs in the system instructions, not in the
                    # user's request. A greeting must not acquire an invented delivery task.
                    assert contexts[-1] == [{'role': 'user', 'content': text}]
                    saved = client.get(path).json()['messages']
                    assert saved[0]['text'] == text
                    assert saved[-1]['status'] == 'complete'


def test_a_turn_writes_its_timing_beside_its_runtime_state(assistant, monkeypatch, tmp_path):
    client, path, _ = assistant
    async def stream(self, run):
        yield {'type': 'tool', 'id': 'cli:1', 'name': 'opendirector', 'status': 'running',
               'timing': {'spawn': 1.1}}
        yield {'type': 'tool', 'id': 'cli:1', 'name': 'opendirector', 'status': 'complete',
               'timing': {'spawn': 1.1, 'work': 0.2}}
        yield {'type': 'delta', 'text': '已导出。'}
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    conversation = client.get(path).json()['conversationId']
    turn = str(uuid4())
    response = client.post(path + '/turns', json={'id': turn, 'runtime': 'default',
        'conversationId': conversation, 'text': '导出视频'})
    assert response.status_code == 200, response.text
    assert frames(response)[-1]['error'] is None

    ledger = json.loads(next(tmp_path.glob(f'**/agent-runs/timing/{turn}.json')).read_text(encoding='utf-8'))
    assert ledger['summary']['calls'] == 1
    assert ledger['summary']['decomposed'] == 1
    assert ledger['summary']['spawnSeconds'] == 1.1
    assert ledger['calls'][0]['work'] == 0.2

    # Measurement stays out of the turn the user and the next run read back.
    saved = client.get(path).json()['messages'][-1]
    assert 'timing' not in json.dumps(saved['tools'])
    assert conversation_messages(tmp_path)[-1] == saved


def test_background_turn_keeps_write_session_and_checks_revisions(tmp_path_factory):
    for browser_state in ['closed', 'expired', 'edited']:
        tmp_path = tmp_path_factory.mktemp('case')
        with pytest.MonkeyPatch.context() as monkeypatch:
            with make_assistant_case(tmp_path, monkeypatch) as assistant:
                check_background_turn_keeps_write_session_and_checks_revisions(assistant, monkeypatch, browser_state)


def check_background_turn_keeps_write_session_and_checks_revisions(assistant, monkeypatch, browser_state):
    client, path, _ = assistant
    root = path.removesuffix('/assistant')
    project_id = root.rsplit('/', 1)[1]
    browser_session = client.headers['X-OpenDirector-Session']
    spec_id = str(uuid4())
    created = client.post(root + '/commands', json={
        'type': 'generationSpec.create', 'projectId': project_id, 'commandId': str(uuid4()),
        'payload': {'spec': {'id': spec_id, 'projectId': project_id, 'kind': 'text', 'purpose': 'draft'}},
    }).json()
    assert created['status'] == 'applied', created
    monkeypatch.setattr(LocalProjects, 'LEASE_SECONDS', 1.5)
    assert client.post(root + '/open').status_code == 200
    release = threading.Event()
    results = {}

    def update_prompt(prompt):
        return {'type': 'generationSpec.setPrompt', 'payload': {'specId': spec_id, 'prompt': prompt},
                'expectedVersions': [{'objectType': 'generation_spec', 'id': spec_id, 'revision': 1}]}

    async def stream(self, run, gateway):
        results['session'] = run.session
        results['store'] = gateway.business.projects.local
        yield {'type': 'delta', 'text': 'Waiting for generation'}
        assert await asyncio.to_thread(release.wait, 10)
        results['prompt'] = (await gateway.call('save', 'execute_command', update_prompt('Agent draft'))).value
        results['asset'] = (await gateway.call('publish', 'execute_command', {
            'type': 'asset.writeText', 'payload': {'name': 'Result.md', 'text': 'Agent result'},
        })).value
        yield {'type': 'delta', 'text': 'Finished'}

    # The fixture normally doubles AgentRuntimes.stream. Restore the shared
    # gateway and double only the adapter's model output for this regression.
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', runtime_stream)
    monkeypatch.setattr(NativeRuntime, 'stream', stream)
    turn_id = str(uuid4())
    disconnect_turn(client, path, turn_id)
    try:
        store = results['store']
        run_session = results['session']
        session_path = '/api/creation/sessions/'
        if browser_state != 'expired':
            assert client.delete(session_path + browser_session).status_code == 200
        # Wait past the original lease, so the test needs server renewal.
        time.sleep(store.LEASE_SECONDS + 0.05)
        assert client.post(path + f'/turns/{turn_id}/stop').status_code == 409
        if browser_state == 'closed':
            rename = {'type': 'project.rename', 'projectId': project_id, 'commandId': str(uuid4()),
                      'payload': {'name': 'Moved project'},
                      'expectedVersions': [{'objectType': 'project', 'id': project_id, 'revision': 1}]}
            assert client.post(root + '/commands', json=rename).status_code == 409
        if browser_state == 'edited':
            other_window = {'X-OpenDirector-Session': str(uuid4())}
            assert client.post(root + '/open', headers=other_window).status_code == 200
            receipt = client.post(root + '/commands', headers=other_window, json={
                **update_prompt('User draft'), 'projectId': project_id, 'commandId': str(uuid4()),
            }).json()
            assert receipt['status'] == 'applied', receipt
    finally:
        release.set()

    response = client.get(path + f'/turns/{turn_id}/events')
    if response.status_code == 200:
        assert frames(response)[-1]['error'] is None
    else:
        assert response.status_code == 404, response.text
    assert client.get(path).json()['messages'][-1]['status'] == 'complete'
    snapshot = client.get(root).json()
    spec = next(spec for spec in snapshot['generationSpecs'] if spec['id'] == spec_id)
    assert results['asset'].get('status') == 'applied', results['asset']
    assert any(asset['name'] == 'Result.md' for asset in snapshot['assets'])
    assert run_session != browser_session
    if browser_state == 'edited':
        assert results['prompt']['status'] == 'rejected'
        assert results['prompt']['issues'][0]['code'] == 'revision_conflict'
        assert spec['prompt'] == 'User draft'
    else:
        assert results['prompt']['status'] == 'applied'
        assert spec['prompt'] == 'Agent draft'
    with store.transaction() as db:
        assert db.execute('SELECT 1 FROM sessions WHERE id=?',
                          (store.agent_session_key(run_session),)).fetchone() is None


def previous_fold(events):
    """How a turn folded tool events before they were indexed by call ID."""
    activities, text = [], ''
    for event in events:
        if event['type'] == 'delta':
            text += event['text']
        if event['type'] != 'tool':
            continue
        previous = next((item for item in activities if item['id'] == event['id']), None)
        activity = {**{key: value for key, value in event.items() if key not in {'type', 'timing'}},
                    'textOffset': previous['textOffset'] if previous else len(text)}
        if previous is None:
            activities.append(activity)
        else:
            activities[activities.index(previous)] = activity
    return activities


def test_tool_records_keep_order_status_and_first_offset_across_many_events(tmp_path_factory):
    for calls in [3, 2500]:
        tmp_path = tmp_path_factory.mktemp('case')
        with pytest.MonkeyPatch.context() as monkeypatch:
            with make_assistant_case(tmp_path, monkeypatch) as assistant:
                check_tool_records_keep_order_status_and_first_offset_across_many_events(assistant, monkeypatch, calls)


def check_tool_records_keep_order_status_and_first_offset_across_many_events(assistant, monkeypatch, calls):
    client, path, _ = assistant
    events = [{'type': 'delta', 'text': 'Start. '}]
    for index in range(calls):
        identity = f'cli:{index}'
        events.append({'type': 'tool', 'id': identity, 'name': 'opendirector job wait', 'status': 'running',
                       'timing': {'spawn': 0.1}})
        if index % 2:
            events.append({'type': 'delta', 'text': f'{index} '})
        if index >= 1:
            events.append({'type': 'tool', 'id': f'cli:{index - 1}', 'name': 'opendirector job wait',
                           'status': 'failed' if index % 7 == 0 else 'complete', 'result': str(index)})
    events.append({'type': 'tool', 'id': f'cli:{calls - 1}', 'name': 'opendirector job wait', 'status': 'complete'})
    events.append({'type': 'tool', 'id': 'cli:0', 'name': 'opendirector job wait', 'status': 'complete', 'result': 'again'})

    async def stream(self, run):
        for event in events:
            yield event
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    cid = client.get(path).json()['conversationId']
    saved = frames(send(client, path, cid, 'Wait'))[-1]['conversation']['messages'][-1]
    assert saved['tools'] == previous_fold(events)
    assert [item['id'] for item in saved['tools']] == [f'cli:{index}' for index in range(calls)]
    assert all('timing' not in item for item in saved['tools'])


def test_wait_outcome_streams_over_sse_and_persists_across_conversation_reload(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_wait_outcome_streams_over_sse_and_persists_across_conversation_reload(assistant, monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_cli_transport_wait_outcome_persists_identically_for_numeric_string_and_number_across_reopen(tmp_path, monkeypatch)


def check_wait_outcome_streams_over_sse_and_persists_across_conversation_reload(assistant, monkeypatch):
    client, path, _ = assistant
    all_expired = {
        'kind': 'job.status', 'settled': False, 'satisfied': False,
        'until': 'all', 'waitSeconds': 60, 'statuses': {'running': 2},
    }
    any_satisfied = {
        'kind': 'job.status', 'settled': False, 'satisfied': True,
        'until': 'any', 'waitSeconds': 60, 'statuses': {'succeeded': 1, 'running': 1},
    }
    zero_duration = {
        'kind': 'job.status', 'settled': False, 'satisfied': True,
        'until': 'all', 'waitSeconds': 0, 'statuses': {'running': 1},
    }
    settled = {
        'kind': 'job.status', 'settled': True, 'satisfied': True,
        'until': 'all', 'waitSeconds': 60, 'statuses': {'succeeded': 2},
    }
    events = [
        {'type': 'tool', 'id': 'cli:1', 'name': 'opendirector job wait', 'status': 'running',
         'arguments': {'type': 'job.status', 'waitSeconds': 60, 'until': 'all'}},
        {'type': 'tool', 'id': 'cli:1', 'name': 'opendirector job wait', 'status': 'complete',
         'arguments': {'type': 'job.status', 'waitSeconds': 60, 'until': 'all'}, 'waitOutcome': all_expired},
        {'type': 'tool', 'id': 'cli:2', 'name': 'opendirector job wait', 'status': 'complete',
         'arguments': {'type': 'job.status', 'waitSeconds': 60, 'until': 'any'}, 'waitOutcome': any_satisfied},
        {'type': 'tool', 'id': 'cli:3', 'name': 'opendirector query', 'status': 'complete',
         'arguments': {'type': 'job.status', 'waitSeconds': 0}, 'waitOutcome': zero_duration},
        {'type': 'tool', 'id': 'cli:4', 'name': 'opendirector job wait', 'status': 'complete',
         'arguments': {'type': 'job.status', 'waitSeconds': 60, 'until': 'all'}, 'waitOutcome': settled},
        {'type': 'delta', 'text': 'Done.'},
    ]

    async def stream(self, run):
        for event in events:
            yield event

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    cid = client.get(path).json()['conversationId']
    streamed = frames(send(client, path, cid, 'Check jobs'))
    tool_frames = [frame for frame in streamed if frame.get('type') == 'tool' and frame.get('waitOutcome')]
    expected = [all_expired, any_satisfied, zero_duration, settled]
    assert [frame['waitOutcome'] for frame in tool_frames] == expected

    reloaded = client.get(path).json()['messages'][-1]
    assert [tool['status'] for tool in reloaded['tools']] == ['complete'] * 4
    assert [tool.get('waitOutcome') for tool in reloaded['tools']] == expected


def check_cli_transport_wait_outcome_persists_identically_for_numeric_string_and_number_across_reopen(tmp_path, monkeypatch):
    import asyncio
    import shutil
    import tempfile
    from uuid import UUID
    from opendirector.agent.cli_transport import start_server
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools
    from opendirector.domain.creation.commands import parse_command
    from opendirector.domain.creation.generation import ImageGenerationSpec, InputSnapshot, Job
    from opendirector.domain.creation.models import ModelSnapshot
    from opendirector.domain.creation.project import ProjectSnapshot
    from opendirector.infrastructure.creation_projects import CreationProjects
    from opendirector.infrastructure.model_configs import ModelConfigs

    local = LocalProjects(tmp_path)
    projects = CreationProjects(local)
    session = str(uuid4())
    pid = uuid4()
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}

    model_id, spec_id = uuid4(), uuid4()
    spec = ImageGenerationSpec(
        id=spec_id, projectId=pid, kind='image', purpose='generation', modelConfigId=model_id, prompt='Wait check',
    )
    model = ModelSnapshot(
        modelConfigId=model_id, kind='image', modelId='demo', url='https://model.test/v1', protocol='openai', connectionType='api',
    )
    snapshot = InputSnapshot(spec=spec, model=model)
    running_job = Job(
        id=uuid4(), projectId=pid, inputSnapshot=snapshot, inputFingerprint=snapshot.fingerprint(),
        execution=dict(kind='image', size='2K'), status='running',
    )

    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)
    config = {'id': str(uuid4()), 'modelId': 'test-model', 'kind': 'agent', 'url': 'http://models.test/v1',
              'connectionType': 'api', 'protocol': 'openai', 'authMode': 'none', 'apiKey': ''}
    monkeypatch.setattr(ModelConfigs, 'resolve', lambda *args, include_harness=True, require_running=False: dict(config))

    async def stream(self, run):
        business = AgentTools(CreationProjects(LocalProjects(tmp_path)), None, ModelConfigs(tmp_path))
        gateway = ToolGateway(business, run)
        queue = asyncio.Queue()
        sock_dir = Path(tempfile.mkdtemp(prefix='od-'))
        endpoint = str(sock_dir / 'cli.sock')
        pending = set()
        server, bridge_env = await start_server(gateway, queue, endpoint, pending)
        try:
            requests = [
                ('str-wait', {'type': 'job.status', 'objectIds': [str(running_job.id)], 'waitSeconds': '0.05', 'until': 'all'}),
                ('num-wait', {'type': 'job.status', 'objectIds': [str(running_job.id)], 'waitSeconds': 0.05, 'until': 'all'}),
                ('str-zero', {'type': 'job.status', 'objectIds': [str(running_job.id)], 'waitSeconds': '0'}),
            ]
            for req_id, arguments in requests:
                if bridge_env:
                    reader, writer = await asyncio.open_connection(
                        bridge_env['OPENDIRECTOR_AGENT_HOST'], int(bridge_env['OPENDIRECTOR_AGENT_PORT']),
                    )
                else:
                    reader, writer = await asyncio.open_unix_connection(endpoint)
                payload = {
                    'id': req_id, 'cliCommand': 'opendirector job wait',
                    'projectId': str(run.project_id), 'name': 'query', 'arguments': arguments,
                }
                writer.write((json.dumps(payload) + '\n').encode())
                await writer.drain()
                response = json.loads(await reader.readline())
                assert response['error'] is None, response
                writer.close()
                await writer.wait_closed()
                yield await asyncio.wait_for(queue.get(), 5)
                yield await asyncio.wait_for(queue.get(), 5)
            yield {'type': 'delta', 'text': 'Checked.'}
        finally:
            await gateway.close()
            server.close()
            await server.wait_closed()
            await asyncio.gather(*pending, return_exceptions=True)
            shutil.rmtree(sock_dir, ignore_errors=True)

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    root = f'/api/creation/projects/{pid}'
    with TestClient(create_app(local), headers=headers) as client:
        assert client.post(root + '/commands', json={
            'type': 'project.create', 'projectId': str(pid), 'commandId': str(uuid4()), 'payload': {'name': 'Transport Wait'},
        }).status_code == 200
        assert client.post(root + '/open').status_code == 200

        def add_running_job(before):
            data = before.model_dump()
            data['generationSpecs'] = [spec]
            data['jobs'] = [running_job]
            return ProjectSnapshot.model_validate(data)

        seed = parse_command(dict(commandId=uuid4(), projectId=pid, type='generationSpec.create', expectedVersions=[], payload={'spec': spec}))
        projects.commit(seed, add_running_job, session=session)

        path = root + '/assistant'
        cid = client.get(path).json()['conversationId']
        streamed = frames(send(client, path, cid, 'Check running job'))
        tool_frames = [frame for frame in streamed if frame.get('type') == 'tool' and frame.get('waitOutcome')]
        assert len(tool_frames) == 3

    with TestClient(create_app(LocalProjects(tmp_path)), headers=headers) as reopened:
        saved = reopened.get(f'/api/creation/projects/{UUID(str(pid))}/assistant').json()['messages'][-1]
        outcomes = [tool.get('waitOutcome') for tool in saved['tools']]
        expected_expired = {
            'kind': 'job.status', 'settled': False, 'satisfied': False,
            'until': 'all', 'waitSeconds': 0.05, 'statuses': {'running': 1},
        }
        expected_zero = {
            'kind': 'job.status', 'settled': False, 'satisfied': True,
            'until': 'all', 'waitSeconds': 0.0, 'statuses': {'running': 1},
        }
        assert outcomes == [expected_expired, expected_expired, expected_zero]
        assert outcomes[0] == outcomes[1]


def test_blocked_lease_renewal_cannot_resurrect_session_after_turn_finishes(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_blocked_lease_renewal_cannot_resurrect_session_after_turn_finishes(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_stop_during_blocked_dispatch_renewal_cannot_resurrect_session(assistant, monkeypatch, tmp_path)


def check_blocked_lease_renewal_cannot_resurrect_session_after_turn_finishes(assistant, monkeypatch, tmp_path):
    client, path, _ = assistant
    project = path.removesuffix('/assistant')
    pid = project.rsplit('/', 1)[1]
    origin = client.get(path).json()['conversationId']
    assert client.post(project + '/open').status_code == 200

    entered_renew = threading.Event()
    release_renew = threading.Event()
    finish_turn = threading.Event()
    captured_guards = []
    renew_results = []
    sessions = []
    orig_renew = CreationProjects.renew_agent_turn_lease

    def blocked_renew(self, project_id, session, expected_path, *, still_active=None):
        if still_active is not None and not captured_guards:
            captured_guards.append(still_active)
            entered_renew.set()
            assert release_renew.wait(5)
        result = orig_renew(self, project_id, session, expected_path, still_active=still_active)
        renew_results.append((still_active is not None, result))
        return result

    async def stream(self, run):
        sessions.append(run.session)
        yield {'type': 'delta', 'text': 'Working'}
        assert await asyncio.to_thread(finish_turn.wait, 5)
        yield {'type': 'delta', 'text': ' done'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(CreationProjects, 'renew_agent_turn_lease', blocked_renew)
    monkeypatch.setattr(LocalProjects, 'LEASE_SECONDS', 0.15)
    store = LocalProjects(tmp_path)

    turn = str(uuid4())
    disconnect_turn(client, path, turn, conversation_id=origin)
    try:
        assert entered_renew.wait(5)
        with store.transaction() as db:
            db.execute('DELETE FROM sessions WHERE id=?', (store.agent_session_key(sessions[0]),))
        finish_turn.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and captured_guards[0]():
            time.sleep(0.01)
        assert captured_guards[0]() is False
    finally:
        finish_turn.set()
        release_renew.set()

    settled = client.get(path + f'/turns/{turn}/events')
    assert settled.status_code in (200, 404), settled.text
    with store.transaction() as db:
        rows = db.execute("SELECT id FROM sessions WHERE id LIKE 'agent:%'").fetchall()
    assert rows == []
    assert any(has_guard and result is False for has_guard, result in renew_results)
    store.release(client.headers['X-OpenDirector-Session'])
    rev = client.get(project).json()['project']['revision']
    renamed = client.post(project + '/commands', json={
        'commandId': str(uuid4()), 'projectId': pid, 'type': 'project.rename',
        'expectedVersions': [{'objectType': 'project', 'id': pid, 'revision': rev}],
        'payload': {'name': 'RenamedAfterFinish'},
    })
    assert renamed.status_code == 200 and renamed.json()['status'] == 'applied', renamed.text


def check_stop_during_blocked_dispatch_renewal_cannot_resurrect_session(assistant, monkeypatch, tmp_path):
    client, path, _ = assistant
    project = path.removesuffix('/assistant')
    pid = project.rsplit('/', 1)[1]
    origin = client.get(path).json()['conversationId']
    assert client.post(project + '/open').status_code == 200

    entered_dispatch_renew = threading.Event()
    release_dispatch_renew = threading.Event()
    finish_first = threading.Event()
    captured_guards = []
    renew_results = []
    sessions = []
    orig_renew = CreationProjects.renew_agent_turn_lease

    def blocked_dispatch_renew(self, project_id, session, expected_path, *, still_active=None):
        if still_active is not None:
            captured_guards.append(still_active)
            entered_dispatch_renew.set()
            assert release_dispatch_renew.wait(5)
        result = orig_renew(self, project_id, session, expected_path, still_active=still_active)
        renew_results.append((still_active is not None, result))
        return result

    async def stream(self, run):
        sessions.append(run.session)
        yield {'type': 'delta', 'text': 'First reply'}
        assert await asyncio.to_thread(finish_first.wait, 5)

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(CreationProjects, 'renew_agent_turn_lease', blocked_dispatch_renew)
    monkeypatch.setattr(LocalProjects, 'LEASE_SECONDS', 60)
    store = LocalProjects(tmp_path)

    turn = str(uuid4())
    disconnect_turn(client, path, turn, conversation_id=origin)
    try:
        queued = client.post(path + '/messages', json={
            'id': str(uuid4()), 'runtime': 'default', 'conversationId': origin,
            'text': 'Queued prompt', 'modelId': str(uuid4()),
        })
        assert queued.status_code == 202
        with store.transaction() as db:
            db.execute('DELETE FROM sessions WHERE id=?', (store.agent_session_key(sessions[0]),))
        finish_first.set()
        assert entered_dispatch_renew.wait(5)
        stop_result = []
        stop_thread = threading.Thread(target=lambda: stop_result.append(client.post(path + f'/turns/{turn}/stop')))
        stop_thread.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and captured_guards[0]():
            time.sleep(0.01)
        assert captured_guards[0]() is False
    finally:
        finish_first.set()
        release_dispatch_renew.set()

    stop_thread.join(timeout=5)
    assert stop_result and stop_result[0].status_code == 200, stop_result
    settled = client.get(path + f'/turns/{turn}/events')
    assert settled.status_code in (200, 404), settled.text
    with store.transaction() as db:
        assert db.execute("SELECT id FROM sessions WHERE id LIKE 'agent:%'").fetchall() == []
    assert any(has_guard and result is False for has_guard, result in renew_results)
    store.release(client.headers['X-OpenDirector-Session'])
    rev = client.get(project).json()['project']['revision']
    renamed = client.post(project + '/commands', json={
        'commandId': str(uuid4()), 'projectId': pid, 'type': 'project.rename',
        'expectedVersions': [{'objectType': 'project', 'id': pid, 'revision': rev}],
        'payload': {'name': 'RenamedAfterStop'},
    })
    assert renamed.status_code == 200 and renamed.json()['status'] == 'applied', renamed.text


def test_stop_during_committed_dispatch_settles_queued_turn(tmp_path_factory):
    for slow in [False, True]:
        tmp_path = tmp_path_factory.mktemp('case')
        with pytest.MonkeyPatch.context() as monkeypatch:
            with make_assistant_case(tmp_path, monkeypatch) as assistant:
                check_stop_during_committed_dispatch_settles_queued_turn(assistant, monkeypatch, tmp_path, slow)


def check_stop_during_committed_dispatch_settles_queued_turn(assistant, monkeypatch, tmp_path, slow):
    client, path, _ = assistant
    cid = client.get(path).json()['conversationId']
    first, second = str(uuid4()), str(uuid4())
    finish, committed, release, stopped = (threading.Event() for _ in range(4))
    dispatch = agent.Conversations.dispatch
    assign = agent.Chain.__setattr__
    started = []

    def mark_stop(chain, key, value):
        assign(chain, key, value)
        if key == 'stopped' and value:
            stopped.set()

    def hold_dispatch(*args, **kwargs):
        result = dispatch(*args, **kwargs)
        if result and result['message']['id'] == second:
            committed.set()
            assert release.wait(5)
        return result

    async def stream(self, run):
        started.append(run.session)
        yield {'type': 'delta', 'text': 'First reply'}
        assert await asyncio.to_thread(finish.wait, 5)

    monkeypatch.setattr(agent.Chain, '__setattr__', mark_stop)
    monkeypatch.setattr(agent.Conversations, 'dispatch', hold_dispatch)
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    disconnect_turn(client, path, first, conversation_id=cid)
    replies = []
    try:
        assert client.post(path + '/messages', json={
            'id': second, 'runtime': 'default', 'conversationId': cid,
            'text': 'Queued prompt', 'modelId': str(uuid4()),
        }).status_code == 202
        finish.set()
        assert committed.wait(5)
        stop = threading.Thread(target=lambda: replies.append(
            client.post(path + f'/turns/{first}/stop?conversationId={cid}')))
        stop.start()
        assert stopped.wait(5)
        if slow:
            stop.join(1.3)
            assert not stop.is_alive()
    finally:
        finish.set()
        release.set()
    stop.join(5)
    assert replies[0].json()['pending'] is slow
    if slow:
        assert client.get(path + f'/turns/{second}/events').status_code in (200, 404)
    assert len(started) == 1
    assert client.get(path).json()['messages'][-1]['status'] == 'stopped'
    with LocalProjects(tmp_path).transaction() as db:
        assert not db.execute("SELECT id FROM sessions WHERE id LIKE 'agent:%'").fetchall()


def test_queued_followup_dispatches_after_swept_lease_without_write_tool(assistant, monkeypatch, tmp_path):
    client, path, _ = assistant
    project = path.removesuffix('/assistant')
    origin = client.get(path).json()['conversationId']
    assert client.post(project + '/open').status_code == 200

    first_turn = str(uuid4())
    second_turn = str(uuid4())
    finish_first = threading.Event()
    sessions = []
    store = LocalProjects(tmp_path)

    async def stream(self, run):
        sessions.append(run.session)
        if str(run.turn_id) == first_turn:
            yield {'type': 'delta', 'text': 'First reply'}
            assert await asyncio.to_thread(finish_first.wait, 5)
            return
        assert str(run.turn_id) == second_turn
        yield {'type': 'delta', 'text': 'Follow-up reply'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(LocalProjects, 'LEASE_SECONDS', 60)

    disconnect_turn(client, path, first_turn, conversation_id=origin)
    try:
        queued = client.post(path + '/messages', json={
            'id': second_turn, 'runtime': 'default', 'conversationId': origin,
            'text': 'Second prompt', 'modelId': str(uuid4()),
        })
        assert queued.status_code == 202 and queued.json()['turnId'] == first_turn
        with store.transaction() as db:
            db.execute('DELETE FROM sessions WHERE id=?', (store.agent_session_key(sessions[0]),))
    finally:
        finish_first.set()

    settled = client.get(path + f'/turns/{first_turn}/events')
    assert settled.status_code in (200, 404), settled.text
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        msgs = client.get(path).json()['messages']
        if len(msgs) == 4 and msgs[-1]['status'] == 'complete':
            break
        time.sleep(0.02)
    msgs = client.get(path).json()['messages']
    assert [(m['role'], m['text'], m['status']) for m in msgs] == [
        ('user', '断线测试', 'complete'),
        ('assistant', 'First reply', 'complete'),
        ('user', 'Second prompt', 'complete'),
        ('assistant', 'Follow-up reply', 'complete'),
    ]
    with store.transaction() as db:
        assert db.execute("SELECT id FROM sessions WHERE id LIKE 'agent:%'").fetchall() == []


def rename(client, path, conversation_id, title):
    return client.put(path + f'/conversations/{conversation_id}/title', json={'title': title})


def listing_items(client, path):
    return client.get(path + '/conversations').json()['items']


def test_rename_stores_a_custom_title_and_clearing_it_restores_the_derived_one(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_rename_stores_a_custom_title_and_clearing_it_restores_the_derived_one(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_rename_rejects_an_unknown_conversation(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_rename_rejects_a_title_over_the_limit(assistant)


def check_rename_stores_a_custom_title_and_clearing_it_restores_the_derived_one(assistant):
    client, path, _ = assistant
    cid = client.get(path).json()['conversationId']
    assert client.put(path + '/draft', json={'conversationId': cid,
        'draft': '从草稿派生'}).status_code == 200
    assert [item['title'] for item in listing_items(client, path)] == ['从草稿派生']

    renamed = rename(client, path, cid, '  重命名后的计划  ')
    assert renamed.status_code == 200, renamed.text
    item, = listing_items(client, path)
    assert renamed.json() == item, 'A rename returns the row the list shows'
    assert (item['id'], item['title'], item['titleCustom']) == (
        cid, '重命名后的计划', True)
    assert (item['id'], item['title'], item['titleCustom']) == (cid, '重命名后的计划', True)

    assert client.put(path + '/draft', json={'conversationId': cid,
        'draft': '换一个草稿'}).status_code == 200
    item, = listing_items(client, path)
    assert (item['title'], item['titleCustom']) == ('重命名后的计划', True)

    cleared = rename(client, path, cid, '')
    assert cleared.status_code == 200, cleared.text
    assert (cleared.json()['title'], cleared.json()['titleCustom']) == ('换一个草稿', False)
    item, = listing_items(client, path)
    assert (item['title'], item['titleCustom']) == ('换一个草稿', False)


def check_rename_rejects_an_unknown_conversation(assistant):
    client, path, _ = assistant
    assert rename(client, path, str(uuid4()), '不存在').status_code == 404


def check_rename_rejects_a_title_over_the_limit(assistant):
    client, path, _ = assistant
    cid = client.get(path).json()['conversationId']
    assert rename(client, path, cid, 'x' * 201).status_code == 422


def test_delete_an_archived_conversation_keeps_the_active_one(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_delete_an_archived_conversation_keeps_the_active_one(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_delete_the_active_conversation_promotes_an_archived_one(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_delete_the_last_conversation_starts_a_fresh_one(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_delete_an_unknown_conversation_is_not_found(assistant)


def check_delete_an_archived_conversation_keeps_the_active_one(assistant):
    client, path, _ = assistant
    first = client.get(path).json()['conversationId']
    assert client.put(path + '/draft', json={'conversationId': first,
        'draft': '第一条'}).status_code == 200
    second = str(uuid4())
    assert client.post(path + '/conversations', json={'id': second}).status_code == 200
    assert client.put(path + '/draft', json={'conversationId': second,
        'draft': '第二条'}).status_code == 200

    deleted = client.delete(path + f'/conversations/{first}')
    assert deleted.status_code == 200, deleted.text
    body = deleted.json()
    assert body['activeId'] == second
    assert [item['id'] for item in body['items']] == [second]
    assert [item['id'] for item in listing_items(client, path)] == [second]
    assert client.get(path).json()['draft'] == '第二条'


def check_delete_the_active_conversation_promotes_an_archived_one(assistant):
    client, path, _ = assistant
    first = client.get(path).json()['conversationId']
    assert client.put(path + '/draft', json={'conversationId': first,
        'draft': '旧会话'}).status_code == 200
    second = str(uuid4())
    assert client.post(path + '/conversations', json={'id': second}).status_code == 200
    assert client.put(path + '/draft', json={'conversationId': second,
        'draft': '新会话'}).status_code == 200
    assert client.post(path + f'/conversations/{first}/activate').status_code == 200

    deleted = client.delete(path + f'/conversations/{first}')
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()['activeId'] == second
    current = client.get(path).json()
    assert current['conversationId'] == second
    assert current['draft'] == '新会话'


def check_delete_the_last_conversation_starts_a_fresh_one(assistant):
    client, path, _ = assistant
    only = client.get(path).json()['conversationId']
    assert client.put(path + '/draft', json={'conversationId': only,
        'draft': '唯一'}).status_code == 200

    deleted = client.delete(path + f'/conversations/{only}')
    assert deleted.status_code == 200, deleted.text
    body = deleted.json()
    assert body['activeId'] != only
    assert [item['id'] for item in body['items']] == [body['activeId']]
    assert body['items'][0]['messageCount'] == 0
    assert body['items'][0]['hasDraft'] is False
    fresh = client.get(path).json()
    assert fresh['conversationId'] == body['activeId']
    assert fresh['messages'] == []
    assert fresh.get('draft') == ''


def check_delete_an_unknown_conversation_is_not_found(assistant):
    client, path, _ = assistant
    assert client.delete(path + f'/conversations/{uuid4()}').status_code == 404


def test_deleting_a_conversation_keeps_its_traces_and_project_assets(assistant, tmp_path):

    from io import BytesIO
    from PIL import Image

    client, path, _ = assistant
    base = path.removesuffix('/assistant')
    handle = str(uuid4())
    image = BytesIO()
    Image.new('RGB', (9, 5), 'navy').save(image, format='PNG')
    uploaded = client.put(base + '/uploads/' + handle, content=image.getvalue(),
        headers={'X-Asset-Name': 'kept.png'})
    assert uploaded.status_code == 200, uploaded.text
    imported = client.post(base + '/commands', json={'type': 'asset.import',
        'commandId': str(uuid4()), 'projectId': base.rsplit('/', 1)[-1],
        'payload': {'uploadHandle': handle, 'name': 'kept.png', 'expectedKind': 'image'}})
    assert imported.status_code == 200, imported.text
    asset_id = imported.json()['changed'][0]['id']
    cid = client.get(path).json()['conversationId']
    frames(send(client, path, cid, '留证据'))
    turn = conversation_messages(tmp_path)[0]['id']
    runs = conversation_dir(tmp_path).parent
    trace = runs / f'{turn}.codex.jsonl'
    trace.write_text(json.dumps({'native': {'type': 'item.completed'}}), encoding='utf-8')
    harness = runs / 'codex-sessions' / cid
    harness.mkdir(parents=True)
    (harness / 'session.json').write_text('{}', encoding='utf-8')

    deleted = client.delete(path + f'/conversations/{cid}')
    assert deleted.status_code == 200, deleted.text
    assert trace.is_file(), 'A deleted conversation keeps its per-turn traces'
    assert not harness.exists(), 'Its harness session directory goes with the conversation'
    kept = client.get(path + f'/traces/{turn}/codex')
    assert kept.status_code == 200, kept.text
    assert 'item.completed' in kept.text
    assert [asset['id'] for asset in client.get(base).json()['assets']] == [asset_id]


def test_a_busy_harness_directory_is_reported_and_retried(assistant, tmp_path, monkeypatch):
    import shutil

    client, path, _ = assistant
    cid = client.get(path).json()['conversationId']
    assert client.put(path + '/draft', json={'conversationId': cid,
        'draft': '留下清理失败'}).status_code == 200
    runs = conversation_dir(tmp_path).parent
    harness = runs / 'codex-sessions' / cid
    harness.mkdir(parents=True)
    (harness / 'session.json').write_text('{}', encoding='utf-8')
    real = shutil.rmtree

    def busy(target, *args, **kwargs):
        if Path(target) == harness:
            raise OSError('busy')
        return real(target, *args, **kwargs)

    monkeypatch.setattr(shutil, 'rmtree', busy)
    deleted = client.delete(path + f'/conversations/{cid}')
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()['cleanupPending'] == [f'codex-sessions/{cid}']
    assert harness.is_dir(), 'A busy directory stays for a later retry'

    monkeypatch.setattr(shutil, 'rmtree', real)
    retried = client.delete(path + f'/conversations/{deleted.json()["activeId"]}')
    assert retried.status_code == 200, retried.text
    assert retried.json()['cleanupPending'] == []
    assert not harness.exists()


def test_delete_a_generating_conversation_stops_the_run_first(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_delete_a_generating_conversation_stops_the_run_first(assistant, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_messages_for_a_conversation_being_deleted_are_refused(assistant, monkeypatch)


def check_delete_a_generating_conversation_stops_the_run_first(assistant, monkeypatch):
    client, path, _ = assistant
    started = threading.Event()
    async def stream(self, run):
        yield {'type': 'delta', 'text': '尚未完成的回答'}
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    cid = client.get(path).json()['conversationId']
    turn_id = str(uuid4())
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(client.post, path + '/turns', json={
            'id': turn_id, 'runtime': 'default', 'conversationId': cid, 'text': '删除我'})
        assert started.wait(5)
        deleted = client.delete(path + f'/conversations/{cid}')
        assert deleted.status_code == 200, deleted.text
        assert pending.result(timeout=5).status_code == 200
    body = deleted.json()
    assert body['activeId'] != cid
    assert cid not in {item['id'] for item in body['items']}
    current = client.get(path).json()
    assert current['conversationId'] == body['activeId']
    assert current['messages'] == []


def check_messages_for_a_conversation_being_deleted_are_refused(assistant, monkeypatch):
    client, path, _ = assistant
    started, stopping = threading.Event(), threading.Event()
    release = threading.Event()

    async def stream(self, run):
        yield {'type': 'delta', 'text': '还在回答'}
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopping.set()
            await asyncio.to_thread(release.wait, 5)
            raise

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    cid = client.get(path).json()['conversationId']
    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/turns', json={
            'id': str(uuid4()), 'runtime': 'default', 'conversationId': cid, 'text': '先回答'})
        assert started.wait(5)
        deleting = pool.submit(client.delete, path + f'/conversations/{cid}')
        assert stopping.wait(5)
        try:
            for addressed in ({'conversationId': cid}, {}):
                refused = client.post(path + '/messages', json={
                    'id': str(uuid4()), 'runtime': 'default', 'text': '趁乱插一句', **addressed})
                assert refused.status_code == 409, refused.text
        finally:
            release.set()
        deleted = deleting.result(timeout=10)
        assert running.result(timeout=10).status_code == 200
    assert deleted.status_code == 200, deleted.text
    assert cid not in {item['id'] for item in deleted.json()['items']}
    assert '趁乱插一句' not in json.dumps(deleted.json(), ensure_ascii=False)
    assert client.get(path).json()['messages'] == []


def test_a_message_sent_while_the_delete_waits_after_the_chain_retired_is_refused(tmp_path_factory):
    for endpoint in ['/messages', '/turns']:
        tmp_path = tmp_path_factory.mktemp('case')
        with pytest.MonkeyPatch.context() as monkeypatch:
            with make_assistant_case(tmp_path, monkeypatch) as assistant:
                check_a_message_sent_while_the_delete_waits_after_the_chain_retired_is_refused(assistant, monkeypatch, endpoint)


def check_a_message_sent_while_the_delete_waits_after_the_chain_retired_is_refused(
        assistant, monkeypatch, endpoint):
    client, path, _ = assistant
    started, waiting = threading.Event(), threading.Event()
    release = threading.Event()

    async def stream(self, run):
        yield {'type': 'delta', 'text': '还在回答'}
        started.set()
        await asyncio.Event().wait()

    def held_cancel_queued(self, project_id, session=None, conversation_id=None):
        waiting.set()
        assert release.wait(5)
        return []

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(agent.Conversations, 'cancel_queued', held_cancel_queued)
    cid = client.get(path).json()['conversationId']
    with ThreadPoolExecutor() as pool:
        running = pool.submit(client.post, path + '/turns', json={
            'id': str(uuid4()), 'runtime': 'default', 'conversationId': cid, 'text': '先回答'})
        assert started.wait(5)
        deleting = pool.submit(client.delete, path + f'/conversations/{cid}')
        assert waiting.wait(5)
        sending = pool.submit(client.post, path + endpoint, json={
            'id': str(uuid4()), 'runtime': 'default', 'text': '趁乱插一句'})
        time.sleep(0.2)
        release.set()
        refused = sending.result(timeout=10)
        deleted = deleting.result(timeout=10)
        assert running.result(timeout=10).status_code == 200
    assert refused.status_code == 409, refused.text
    assert '正在删除' in refused.text, refused.text
    assert deleted.status_code == 200, deleted.text
    assert cid not in {item['id'] for item in deleted.json()['items']}
    assert client.get(path).json()['messages'] == []


def test_split_index_retains_v1_and_recovers_interrupted_write_and_deletion(tmp_path, monkeypatch):
    runs = tmp_path / 'agent-runs'
    runs.mkdir()
    root, other, alias = (str(uuid4()) for _ in range(3))
    pid = uuid4()
    old = runs / 'conversation.json'
    old.write_text(json.dumps({'conversationId': root, 'messages': [], 'reusedCreateIds': [alias],
                               'archivedConversations': [{'conversationId': other, 'messages': []}]}))
    original = old.read_bytes()
    index = disk_store.ConversationIndex(tmp_path, pid)
    assert index.get(alias)['conversationId'] == root
    assert old.read_bytes() == original
    assert index.state_file.is_file() and index.summaries_file.is_file()
    assert index._stream_path(root).is_file() and index._stream_path(other).is_file()
    index.save(index.get(other), activate=True)
    assert old.read_bytes() == original
    index = disk_store.ConversationIndex(tmp_path, pid)
    replace = local_projects._replace_json
    turn = str(uuid4())
    stream = index._stream_path(root)
    before_stream = stream.read_bytes()

    def fail_state(temporary, path):
        if path == index.state_file:
            raise OSError('crash before publishing state')
        replace(temporary, path)

    monkeypatch.setattr(local_projects, '_replace_json', fail_state)
    with pytest.raises(OSError):
        index.save({**index.get(root), 'messages': [{'id': turn, 'role': 'user', 'text': 'started'}]},
                   activate=True)
    assert stream.read_bytes() == before_stream
    monkeypatch.setattr(local_projects, '_replace_json', replace)
    recovered = disk_store.ConversationIndex(tmp_path, pid)
    assert recovered.get(root)['messages'] == [] and recovered.active == other
    updated = recovered.get(root)
    updated['messages'] = [{'id': turn, 'role': 'user', 'text': 'started'}]
    recovered.save(updated)
    other_stream = recovered._stream_path(other)
    other_bytes = other_stream.read_bytes()
    recovered.save(remove=root)
    assert not recovered._stream_path(root).exists()
    assert (recovered.archive_dir / root / 'stream.jsonl').is_file()
    assert other_stream.read_bytes() == other_bytes
    reopened = disk_store.ConversationIndex(tmp_path, pid)
    for cid in (root, alias):
        with pytest.raises(agent.ProjectError):
            reopened.get(cid)
        assert cid in reopened.data['deletingIds']
    assert reopened.get(other)['messages'] == []
    assert not reopened.cleanup()
    assert old.read_bytes() == original


def test_context_budget_returns_a_diagnosable_error(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_context_budget_returns_a_diagnosable_error(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_context_budget_error_is_localized_in_english(assistant, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_context_budget_drops_old_turns_before_streaming(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_context_budget_omits_the_note_when_only_the_last_message_fits(assistant, monkeypatch, tmp_path)


def check_context_budget_returns_a_diagnosable_error(assistant, monkeypatch, tmp_path):
    client, path, contexts = assistant
    monkeypatch.setenv('OPENDIRECTOR_CONTEXT_BUDGET_BYTES', '4096')
    cid = client.get(path).json()['conversationId']
    turn_id = str(uuid4())
    events = frames(send(client, path, cid, 'x' * 6000, turn_id=turn_id))
    reply = events[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'interrupted'
    assert reply['errorCode'] == 'context_budget_exceeded'
    assert '上下文' in reply['error']
    assert '精简当前消息' in reply['error']
    assert '新建对话' in reply['error']
    assert '清理已归档对话' in reply['error']
    assert contexts == []
    timing = json.loads(next(tmp_path.glob(f'**/agent-runs/timing/{turn_id}.json')).read_text())
    budget = timing['summary']['contextBudget']
    assert (budget['limit'], budget['bytes'] > 4096, budget['omittedTurns']) == (4096, True, 0)
    assert timing['calls'] == []


def check_context_budget_error_is_localized_in_english(assistant, monkeypatch):
    client, path, contexts = assistant
    monkeypatch.setenv('OPENDIRECTOR_CONTEXT_BUDGET_BYTES', '4096')
    cid = client.get(path).json()['conversationId']
    events = frames(send(client, path, cid, 'x' * 6000, headers={'Accept-Language': 'en-US'}))
    reply = events[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'interrupted'
    assert reply['errorCode'] == 'context_budget_exceeded'
    assert 'request budget' in reply['error']
    assert 'Shorten the current message' in reply['error']
    assert 'start a new conversation' in reply['error']
    assert 'clear archived conversations' in reply['error']
    assert contexts == []


def check_context_budget_drops_old_turns_before_streaming(assistant, monkeypatch, tmp_path):
    client, path, contexts = assistant
    monkeypatch.setenv('OPENDIRECTOR_CONTEXT_BUDGET_BYTES', '4000')
    cid = client.get(path).json()['conversationId']
    send(client, path, cid, 'a' * 2500)
    turn_id = str(uuid4())
    send(client, path, cid, 'b' * 2500, turn_id=turn_id)
    assert len(contexts[-1]) == 1
    assert contexts[-1][0]['content'].startswith('Earlier 1 turn omitted to fit the context budget.')
    assert contexts[-1][0]['content'].endswith('b' * 2500)
    saved = client.get(path).json()['messages']
    assert [message['text'] for message in saved if message['role'] == 'user'] == ['a' * 2500, 'b' * 2500]
    timing = json.loads(next(tmp_path.glob(f'**/agent-runs/timing/{turn_id}.json')).read_text())
    budget = timing['summary']['contextBudget']
    assert (budget['limit'], budget['omittedTurns'], budget['bytes'] <= 4000) == (4000, 1, True)
    assert timing['summary']['calls'] > 0


def check_context_budget_omits_the_note_when_only_the_last_message_fits(assistant, monkeypatch, tmp_path):
    client, path, contexts = assistant
    last = 'b' * 2500
    bare = estimate_context([{'role': 'user', 'content': last}]).bytes
    monkeypatch.setenv('OPENDIRECTOR_CONTEXT_BUDGET_BYTES', str(bare))
    cid = client.get(path).json()['conversationId']
    send(client, path, cid, 'a' * 2500)
    turn_id = str(uuid4())
    events = frames(send(client, path, cid, last, turn_id=turn_id))
    assert events[-1]['conversation']['messages'][-1]['status'] == 'complete'
    assert contexts[-1] == [{'role': 'user', 'content': last}]
    timing = json.loads(next(tmp_path.glob(f'**/agent-runs/timing/{turn_id}.json')).read_text())
    budget = timing['summary']['contextBudget']
    assert (budget['limit'], budget['omittedTurns'], budget['bytes']) == (bare, 1, bare)


def test_context_budget_does_not_resume_native_session_after_trimming(assistant, monkeypatch):
    client, path, _ = assistant
    resumed = []

    async def stream(self, run):
        saved = run.native_session({})
        resumed.append(saved['sessionId'] if saved else None)
        run.save_native_session('native-session', {})
        yield {'type': 'delta', 'text': 'ok'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setenv('OPENDIRECTOR_CONTEXT_BUDGET_BYTES', '5500')
    cid = client.get(path).json()['conversationId']
    send(client, path, cid, 'a' * 4000)
    send(client, path, cid, 'b' * 2500)
    send(client, path, cid, 'c' * 2500)

    assert resumed == [None, None, None]


@pytest.mark.parametrize('sender,reader', [('zh-CN', 'en-US'), ('en-US', 'zh-CN')])
@pytest.mark.parametrize('mode', ['auto', 'ask'])
def test_turn_failure_follows_reader_language(assistant, monkeypatch, sender, reader, mode):
    client, path, _ = assistant
    turn_id = str(uuid4())
    started = threading.Event()
    attached = threading.Event()
    follow = agent.RunEvents.follow

    async def observe(self, after=0, **kwargs):
        if kwargs.get('language') == reader:
            attached.set()
        async for frame in follow(self, after, **kwargs):
            yield frame

    async def fail(self, run):
        yield {'type': 'delta', 'text': 'partial'}
        started.set()
        assert await asyncio.to_thread(attached.wait, 5)
        raise agent.ProjectError('请登录 CLI。', 401, code='agent_cli_login')

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', fail)
    monkeypatch.setattr(agent.RunEvents, 'follow', observe)
    with ThreadPoolExecutor() as pool:
        request = pool.submit(client.post, path + '/turns', headers={'Accept-Language': sender},
                              json={'id': turn_id, 'runtime': 'codex', 'mode': mode, 'text': 'write'})
        assert started.wait(5)
        watcher = client.get(path + f'/turns/{turn_id}/events', headers={'Accept-Language': reader})
        original = request.result()
    for language, response in ((reader, watcher), (sender, original)):
        end = frames(response)[-1]
        assert end['type'] == 'end'
        conversation = client.get(path, headers={'Accept-Language': language}).json()
        saved = conversation['messages'][-1]
        if mode == 'ask':
            assert conversation['tasks'][0]['error'] == end['conversation']['tasks'][0]['error'] == saved['error']
        assert saved == end['conversation']['messages'][-1]
        assert saved['errorCode'] == 'agent_cli_login' and saved['text'] == 'partial'
        assert saved['error'] == end['error']
        assert ('请登录 CLI。' if language == 'zh-CN' else 'not signed in') in saved['error']
        assert '_errorStatus' not in saved and '_failure' not in end


def _memory_wait(predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _memory_project(client, name):
    pid = str(uuid4())
    root = f'/api/creation/projects/{pid}'
    response = client.post(root + '/commands', json={'type': 'project.create', 'projectId': pid,
        'commandId': str(uuid4()), 'payload': {'name': name}})
    assert response.status_code == 200 and response.json()['status'] == 'applied', response.text
    assert client.post(root + '/open').status_code == 200
    return root


def _memory_directory(tmp_path, root):
    project_id = UUID(root.rsplit('/', 1)[1])
    for folder in (tmp_path / 'projects').iterdir():
        if folder.is_dir() and (folder / 'project.json').is_file():
            manifest = json.loads((folder / 'project.json').read_text(encoding='utf-8'))
            if str(manifest.get('id')) == str(project_id):
                return folder, project_id
    raise AssertionError('project directory missing')


def _memory_store(directory):
    from opendirector.infrastructure.memory_store import MemoryStore
    return MemoryStore(directory)


def _memory_events(store):
    if not store.events_path.is_file():
        return []
    events = []
    for line in store.events_path.read_text(encoding='utf-8').split('\n'):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            events.append(value)
    return events


def _memory_records(directory):
    from opendirector.agent.memory import fold
    return fold(_memory_store(directory).read_versions()[0])


def _seed_preference(directory, project_id, text='image → Model X'):
    from opendirector.domain.memory import MemoryEvidence, MemoryRecord, MemoryScope
    record = MemoryRecord(
        seq=1,
        id=uuid4(),
        projectId=project_id,
        kind='preference',
        status='active',
        scope=MemoryScope(),
        subject='model.image',
        text=text,
        summary=text,
        evidence=(MemoryEvidence(
            turnId=uuid4(),
            conversationId=uuid5(project_id, 'assistant'),
            configFingerprint='sha256:' + 'a' * 64,
            source='preference-change',
        ),),
        confidence=0.9,
        source='test',
        createdAt='2026-01-01T00:00:00Z',
        updatedAt='2026-01-01T00:00:00Z',
    )
    _memory_store(directory).append_record(record)
    return record


def _memory_turn(client, path, conversation_id, text, **extra):
    response = client.post(path + '/turns', json={
        'id': extra.pop('turn_id', str(uuid4())),
        'runtime': 'default',
        'conversationId': conversation_id,
        'text': text,
        **extra,
    })
    assert response.status_code == 200, response.text
    return response


def test_memory_off_creates_no_sidecar_and_shadow_matches_off_context(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_off_creates_no_sidecar_and_shadow_matches_off_context(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_shadow_extracts_signals_without_modifying_context_or_conversation(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_shadow_reply_does_not_wait_for_the_memory_lock(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_conversation_delete_waits_for_memory_lock_without_holding_catalog_lock(assistant, monkeypatch, tmp_path)


def check_memory_off_creates_no_sidecar_and_shadow_matches_off_context(assistant, monkeypatch, tmp_path):
    client, _, contexts = assistant
    root_a = _memory_project(client, f'Memory Off {uuid4().hex[:8]}')
    root_b = _memory_project(client, f'Memory Shadow {uuid4().hex[:8]}')
    root_c = _memory_project(client, f'Memory Unused {uuid4().hex[:8]}')
    dir_a, pid_a = _memory_directory(tmp_path, root_a)
    dir_b, pid_b = _memory_directory(tmp_path, root_b)
    _seed_preference(dir_a, pid_a)
    _seed_preference(dir_b, pid_b)

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'off')
    assert client.post(root_a + '/open').status_code == 200
    cid_a = client.get(root_a + '/assistant').json()['conversationId']
    _memory_turn(client, root_a + '/assistant', cid_a, 'hello off')
    off_context = contexts[-1]
    records_a = _memory_store(dir_a).records_path.read_bytes()
    assert list((dir_a / 'memory' / 'journal').iterdir()) == []
    assert not (dir_a / 'memory' / 'state.json').exists()
    assert not (dir_a / 'memory' / 'events.jsonl').exists()

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    assert client.post(root_b + '/open').status_code == 200
    cid_b = client.get(root_b + '/assistant').json()['conversationId']
    _memory_turn(client, root_b + '/assistant', cid_b, 'hello off')
    shadow_context = contexts[-1]
    assert json.dumps(shadow_context, ensure_ascii=False, sort_keys=True) == json.dumps(
        off_context, ensure_ascii=False, sort_keys=True)
    assert '<memory' not in json.dumps(shadow_context, ensure_ascii=False)
    assert _memory_store(dir_a).records_path.read_bytes() == records_a
    store_b = _memory_store(dir_b)
    assert _memory_wait(lambda: len(store_b.read_journal(cid_b)[0]) == 1)
    envelope_events = [event for event in _memory_events(store_b) if event.get('type') == 'shadow_envelope']
    assert len(envelope_events) == 1
    assert envelope_events[0]['injected'] is False
    assert envelope_events[0]['bytes'] > 0
    assert envelope_events[0]['records'] == 1

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'off')
    dir_c, _ = _memory_directory(tmp_path, root_c)
    assert client.post(root_c + '/open').status_code == 200
    cid_c = client.get(root_c + '/assistant').json()['conversationId']
    _memory_turn(client, root_c + '/assistant', cid_c, 'plain off')
    assert not (dir_c / 'memory').exists()


def check_memory_shadow_extracts_signals_without_modifying_context_or_conversation(assistant, monkeypatch, tmp_path):
    client, _, contexts = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Shadow Signals {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    turn_id = str(uuid4())
    response = _memory_turn(client, path, cid, '记住：wide shots', turn_id=turn_id,
                            modelSelections={'image': 'cfg-a'})
    reply = frames(response)[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'complete'
    assert '<memory' not in json.dumps(contexts[-1], ensure_ascii=False)
    store = _memory_store(directory)
    assert _memory_wait(lambda: store.read_state() is not None and
                        store.read_state().counts.active >= 1 and
                        store.read_state().counts.candidate >= 1)
    index = _memory_records(directory)
    preferences = [item for item in index.records.values() if item.kind == 'preference']
    remembers = [item for item in index.records.values() if item.kind == 'fact']
    assert len(preferences) == 1 and preferences[0].status == 'active'
    assert preferences[0].subject == 'model.image' and 'cfg-a' in preferences[0].text
    assert len(remembers) == 1 and remembers[0].status == 'candidate'
    assert remembers[0].text == 'wide shots'
    journal, corrupt = store.read_journal(cid)
    assert not corrupt and len(journal) == 1
    assert (journal[0].turnId, journal[0].status) == (UUID(turn_id), 'complete')
    assert journal[0].preferences == {'image': {'modelConfigId': 'cfg-a', 'modelName': None}}
    state = store.read_state()
    assert state.conversations[cid].lastTurnId == UUID(turn_id)
    assert state.conversations[cid].journalEvents == 1
    saved_user = next(item for item in client.get(path).json()['messages'] if item['role'] == 'user')
    assert saved_user['text'] == '记住：wide shots'
    disk = stream_messages(directory / 'agent-runs' / 'conversations' / 'streams' / f'{cid}.jsonl')
    assert all('<memory' not in str(item.get('text', '')) for item in disk)
    follow_up = _memory_turn(client, path, cid, 'plain follow up')
    assert frames(follow_up)[-1]['conversation']['messages'][-1]['status'] == 'complete'
    assert '<memory' not in json.dumps(contexts[-1], ensure_ascii=False)
    assert _memory_wait(lambda: any(event.get('type') == 'shadow_envelope'
                                    for event in _memory_events(store)))
    shadow_events = [event for event in _memory_events(store) if event.get('type') == 'shadow_envelope']
    assert shadow_events and shadow_events[-1]['injected'] is False
    assert shadow_events[-1]['records'] == 1 and shadow_events[-1]['bytes'] > 0


def test_memory_auto_injects_envelope_before_user_text_and_does_not_persist_it(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_auto_injects_envelope_before_user_text_and_does_not_persist_it(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_auto_does_not_schedule_injected_event_when_context_budget_fails(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_auto_does_not_schedule_envelope_event_when_prefix_is_empty(assistant, monkeypatch, tmp_path)


def check_memory_auto_injects_envelope_before_user_text_and_does_not_persist_it(assistant, monkeypatch, tmp_path):
    client, _, contexts = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Auto {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    _memory_turn(client, path, cid, '记住：candidate only', modelSelections={'image': 'cfg-a'})
    store = _memory_store(directory)
    assert _memory_wait(lambda: store.read_state() is not None and
                        store.read_state().counts.active == 1 and
                        store.read_state().counts.candidate == 1)
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    turn_id = str(uuid4())
    response = _memory_turn(client, path, cid, 'next cut', turn_id=turn_id,
                            modelSelections={'video': 'cfg-v'})
    reply = frames(response)[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'complete'
    content = contexts[-1][-1]['content']
    assert content.startswith('<memory version="sha256:')
    assert 'image → cfg-a' in content
    assert 'candidate only' not in content
    assert '</memory>\n\nnext cut\nUser model preferences for this turn: ' in content
    assert content.index('</memory>') < content.index('next cut') < content.index('User model preferences')
    messages = client.get(path).json()['messages']
    user_turns = [item for item in messages if item['role'] == 'user']
    assert user_turns[-1]['text'] == 'next cut'
    disk = stream_messages(directory / 'agent-runs' / 'conversations' / 'streams' / f'{cid}.jsonl')
    assert '<memory' not in json.dumps(disk, ensure_ascii=False)
    timing = json.loads((directory / 'agent-runs' / 'timing' / f'{turn_id}.json').read_text(encoding='utf-8'))
    assert timing['summary']['contextBudget']['reserve'] > 0
    assert timing['summary']['contextBudget']['reserve'] <= 2048
    assert _memory_wait(lambda: store.read_state() is not None and
                        store.read_state().conversations.get(cid) is not None and
                        store.read_state().conversations[cid].lastInjectedVersion is not None)
    auto_events = [event for event in _memory_events(store) if event.get('type') == 'auto_envelope']
    assert auto_events and auto_events[-1]['injected'] is True


def test_memory_media_cards_render_from_live_references_with_snapshot_parity(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_media_cards_render_from_live_references_with_snapshot_parity(
                assistant, monkeypatch, tmp_path)


def check_memory_media_cards_render_from_live_references_with_snapshot_parity(
        assistant, monkeypatch, tmp_path):
    from io import BytesIO
    from PIL import Image

    client, _, contexts = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    root = _memory_project(client, f'Memory Cards {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    store = _memory_store(directory)
    _seed_preference(directory, pid)
    base = root.removesuffix('/assistant')
    handle = str(uuid4())
    image = BytesIO()
    Image.new('RGB', (13, 7), 'purple').save(image, format='PNG')
    uploaded = client.put(base + '/uploads/' + handle, content=image.getvalue(),
        headers={'X-Asset-Name': 'portrait.png'})
    assert uploaded.status_code == 200, uploaded.text
    imported = client.post(base + '/commands', json={'type': 'asset.import',
        'commandId': str(uuid4()), 'projectId': base.rsplit('/', 1)[-1],
        'payload': {'uploadHandle': handle, 'name': 'portrait.png', 'expectedKind': 'image'}})
    assert imported.status_code == 200, imported.text
    asset_id = imported.json()['changed'][0]['id']
    conversation_id = client.get(path).json()['conversationId']

    def memory_block(prompt):
        start = prompt.index('<memory')
        end = prompt.index('</memory>') + len('</memory>')
        return prompt[start:end]

    first = client.post(path + '/turns', json={
        'id': str(uuid4()), 'runtime': 'default', 'conversationId': conversation_id,
        'text': 'use this portrait', 'assets': [asset_id],
    })
    assert first.status_code == 200, first.text
    assert frames(first)[-1]['error'] is None
    first_prompt = contexts[-1][-1]['content']
    first_block = memory_block(first_prompt)
    assert '- [card]' in first_block
    assert f'"assetId":"{asset_id}"' in first_block
    assert '"media":"image/png 13x7' in first_block
    assert '"status":"current"' in first_block
    assert 'portrait.png' in first_block
    assert 'assets/' not in first_block
    assert first_prompt.index('</memory>') < first_prompt.index('use this portrait')
    assert _memory_wait(lambda: store.context_index_path.is_file() and
                        store.read_context_index() is not None)

    second = client.post(path + '/turns', json={
        'id': str(uuid4()), 'runtime': 'default', 'conversationId': conversation_id,
        'text': 'again', 'assets': [asset_id],
    })
    assert second.status_code == 200, second.text
    assert frames(second)[-1]['error'] is None
    second_block = memory_block(contexts[-1][-1]['content'])
    first_cards = [line for line in first_block.splitlines() if line.startswith('- [card] ')]
    second_cards = [line for line in second_block.splitlines() if line.startswith('- [card] ')]
    assert first_cards and first_cards == second_cards
    assert store.read_context_index() is not None


def check_memory_auto_does_not_schedule_injected_event_when_context_budget_fails(
        assistant, monkeypatch, tmp_path):
    client, _, contexts = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    root = _memory_project(client, f'Memory Auto Budget {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    _seed_preference(directory, pid)
    cid = client.get(path).json()['conversationId']
    recorded = []
    arrived = threading.Event()

    def record(self, project_id, event):
        recorded.append(event)
        arrived.set()

    monkeypatch.setattr(agent.Conversations, 'record_memory_event', record)
    last = 'budget failure turn'
    bare = estimate_context([{'role': 'user', 'content': last}]).bytes
    monkeypatch.setenv('OPENDIRECTOR_CONTEXT_BUDGET_BYTES', str(bare))
    turn_id = str(uuid4())
    response = _memory_turn(client, path, cid, last, turn_id=turn_id)
    reply = frames(response)[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'interrupted'
    assert reply['errorCode'] == 'context_budget_exceeded'
    assert contexts == []
    arrived.wait(0.5)
    assert not [event for event in recorded
                if event.get('type') == 'auto_envelope' and event.get('turnId') == turn_id]


def check_memory_auto_does_not_schedule_envelope_event_when_prefix_is_empty(
        assistant, monkeypatch, tmp_path):
    client, _, contexts = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    root = _memory_project(client, f'Memory Auto Empty {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, _ = _memory_directory(tmp_path, root)
    _memory_store(directory).ensure()
    cid = client.get(path).json()['conversationId']
    recorded = []
    arrived = threading.Event()

    def record(self, project_id, event):
        recorded.append(event)
        arrived.set()

    monkeypatch.setattr(agent.Conversations, 'record_memory_event', record)
    turn_id = str(uuid4())
    response = _memory_turn(client, path, cid, 'empty memory turn', turn_id=turn_id)
    reply = frames(response)[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'complete'
    assert '<memory' not in contexts[-1][-1]['content']
    arrived.wait(0.5)
    assert not [event for event in recorded
                if event.get('type') == 'auto_envelope' and event.get('turnId') == turn_id]


def test_memory_conversation_delete_does_not_recreate_a_trashed_project(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_conversation_delete_does_not_recreate_a_trashed_project(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_conversation_delete_removes_journal_and_state_cursor(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_off_conversation_delete_leaves_existing_journal_untouched(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_event_task_does_not_recreate_a_trashed_project(assistant, monkeypatch, tmp_path)


def check_memory_conversation_delete_does_not_recreate_a_trashed_project(
        assistant, monkeypatch, tmp_path):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Delete Trash {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    _seed_preference(directory, pid)
    store = _memory_store(directory)
    monkeypatch.setattr(recycle, 'recyclable', lambda path: False)
    monkeypatch.setattr(recycle, 'remove', lambda path, *, recoverable: shutil.rmtree(path))
    store.lock.acquire(timeout=0)
    pool = ThreadPoolExecutor()
    try:
        pending = pool.submit(client.delete, path + f'/conversations/{cid}')
        time.sleep(0.2)
        assert not pending.done()
        session = client.headers['X-OpenDirector-Session']
        assert client.delete('/api/creation/sessions/' + session).status_code == 200
        revision = client.get(root).json()['project']['revision']
        trashed = client.post(root + '/commands', json={
            'type': 'project.trash',
            'commandId': str(uuid4()),
            'projectId': str(pid),
            'payload': {},
            'expectedVersions': [{'objectType': 'project', 'id': str(pid), 'revision': revision}],
        })
        assert trashed.status_code == 200, trashed.text
        assert trashed.json()['status'] != 'rejected', trashed.text
        assert not directory.exists()
    finally:
        store.lock.release()
    result = pending.result(timeout=10)
    pool.shutdown()
    assert result.status_code in {404, 409}
    time.sleep(0.2)
    assert not directory.exists()


def test_image_capability_renegotiates_per_turn_and_get_stays_read_only(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_image_capability_renegotiates_per_turn_and_get_stays_read_only(
                assistant, monkeypatch, tmp_path)


def check_image_capability_renegotiates_per_turn_and_get_stays_read_only(assistant, monkeypatch, tmp_path):
    from opendirector.infrastructure.model_configs import ModelConfigs
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    monkeypatch.setenv('OPENDIRECTOR_IMAGE_ATTACHMENTS', 'on')
    root = _memory_project(client, f'Capability Switch {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    vision_id, text_id = str(uuid4()), str(uuid4())
    base = {'kind': 'agent', 'url': 'http://models.test/v1', 'connectionType': 'api',
            'protocol': 'openai', 'authMode': 'none', 'apiKey': ''}
    vision = {**base, 'id': vision_id, 'modelId': 'vision-model',
              'inputModalities': ['text', 'image']}
    text = {**base, 'id': text_id, 'modelId': 'text-model', 'inputModalities': ['text']}
    monkeypatch.setattr(ModelConfigs, 'resolve', lambda self, config_id, kind, *, include_harness=True:
                        dict(vision if str(config_id) == vision_id else text))
    runs = []

    async def capture_stream(self, run):
        runs.append((run.image_capability, run.config_fingerprint))
        yield {'type': 'delta', 'text': 'ok'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', capture_stream)
    store = _memory_store(directory)

    def settled(turn_id, predicate, *, envelope=True):
        def check():
            if not predicate() or not store.context_index_path.is_file():
                return False
            events = {(event.get('type'), event.get('turnId'))
                      for event in _memory_events(store)}
            return ('extract', turn_id) in events and (
                not envelope or ('shadow_envelope', turn_id) in events)
        return _memory_wait(check)

    first_turn = str(uuid4())
    _memory_turn(client, path, cid, 'first preference', turn_id=first_turn,
                 modelId=vision_id, modelSelections={'image': vision_id})
    assert settled(first_turn, lambda: store.read_state() is not None and
                   store.read_state().configFingerprint == runs[0][1] and
                   any(item.kind == 'preference' and item.status == 'active'
                       for item in _memory_records(directory).records.values()),
                   envelope=False)
    vision_capability, vision_fingerprint = runs[0]
    assert vision_capability is not None and vision_capability.supported is True
    assert vision_capability.reason == 'image_input_ready'
    assert vision_capability.transport == 'model-gateway'
    assert vision_capability.transport_version == 'inline-chat-v1'

    def memory_snapshot():
        memory_dir = directory / 'memory'
        return {str(item.relative_to(memory_dir)): (item.stat().st_mtime_ns, item.read_bytes())
                for item in sorted(memory_dir.rglob('*')) if item.is_file()}

    before_get = memory_snapshot()
    first_read = client.get(root + '/memory')
    assert first_read.status_code == 200
    assert first_read.json()['stats']['configFingerprint'] == vision_fingerprint
    assert memory_snapshot() == before_get

    second_turn = str(uuid4())
    _memory_turn(client, path, cid, 'second plain turn', turn_id=second_turn, modelId=text_id)
    assert settled(second_turn, lambda: len(runs) == 2 and store.read_state() is not None and
                   store.read_state().configFingerprint == runs[1][1] and
                   all(item.status == 'candidate'
                       for item in _memory_records(directory).records.values()))
    text_capability, text_fingerprint = runs[1]
    assert text_capability is not None and text_capability.supported is False
    assert text_capability.reason == 'image_input_model_unsupported'
    assert text_capability.model_supports_image is False
    assert text_fingerprint != vision_fingerprint
    before_get = memory_snapshot()
    mismatch_read = client.get(root + '/memory')
    assert mismatch_read.status_code == 200
    body = mismatch_read.json()
    assert body['stats']['configFingerprint'] == text_fingerprint
    preference = next(row for row in body['records'] if row['kind'] == 'preference')
    assert preference['status'] == 'candidate' and preference['configMismatch'] is True
    assert memory_snapshot() == before_get

    third_turn = str(uuid4())
    _memory_turn(client, path, cid, 'runtime switch', turn_id=third_turn,
                 runtime='opencode', modelId=vision_id)
    assert settled(third_turn, lambda: len(runs) == 3 and store.read_state() is not None and
                   store.read_state().configFingerprint == runs[2][1])
    runtime_capability, runtime_fingerprint = runs[2]
    assert runtime_capability is not None and runtime_capability.supported is False
    assert runtime_capability.reason == 'image_input_transport_unsupported'
    assert runtime_capability.transport == 'none' and runtime_capability.transport_version == 'none'
    assert runtime_fingerprint not in {vision_fingerprint, text_fingerprint}

    from opendirector.domain.projects import ProjectError
    missing_id = str(uuid4())

    def reject_missing(self, config_id, kind, *, include_harness=True):
        if str(config_id) == missing_id:
            raise ProjectError('所选模型不存在或类别不符。', 409)
        return dict(vision if str(config_id) == vision_id else text)

    monkeypatch.setattr(ModelConfigs, 'resolve', reject_missing)
    response = client.post(path + '/turns', json={
        'id': str(uuid4()), 'runtime': 'default', 'conversationId': cid,
        'text': 'missing model', 'modelId': missing_id,
    })
    assert response.status_code == 409
    assert len(runs) == 3


def test_memory_config_change_downgrades_active_record_on_next_extraction(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_config_change_downgrades_active_record_on_next_extraction(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_asset_delete_reconciles_tombstone_and_read_reports_missing(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_off_does_not_compute_config_fingerprint(assistant, monkeypatch, tmp_path)


def check_memory_config_change_downgrades_active_record_on_next_extraction(assistant, monkeypatch, tmp_path):
    client, _, contexts = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Config {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    _memory_turn(client, path, cid, 'first preference', modelId=str(uuid4()),
                 modelSelections={'image': 'cfg-a'})
    store = _memory_store(directory)
    assert _memory_wait(lambda: store.read_state() is not None and store.read_state().counts.active >= 1)
    first_fingerprint = store.read_state().configFingerprint
    assert first_fingerprint and first_fingerprint.startswith('sha256:')
    _memory_turn(client, path, cid, 'second plain turn', modelId=str(uuid4()))
    assert _memory_wait(lambda: store.read_state() is not None and
                        store.read_state().configFingerprint not in {None, first_fingerprint} and
                        all(item.status == 'candidate'
                            for item in _memory_records(directory).records.values()))
    response = client.get(root + '/memory')
    assert response.status_code == 200
    body = response.json()
    assert body['stats']['configFingerprint'] == store.read_state().configFingerprint
    preference = next(row for row in body['records'] if row['kind'] == 'preference')
    assert preference['status'] == 'candidate'
    assert preference['configMismatch'] is True


def check_memory_asset_delete_reconciles_tombstone_and_read_reports_missing(assistant, monkeypatch, tmp_path):
    client, _, contexts = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Asset {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']

    async def publish(self, run):
        receipt = await self.business.execute(run.project_id, run.turn_id, run.session,
            'write', 'execute_command',
            {'type': 'asset.writeText', 'payload': {'name': 'shot.md', 'text': 'wide shot'}},
            [], run.config)
        assert receipt['status'] == 'applied'
        yield {'type': 'delta', 'text': 'Written'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', publish)
    response = _memory_turn(client, path, cid, 'write an asset')
    assert frames(response)[-1]['conversation']['messages'][-1]['status'] == 'complete'
    assert _memory_wait(lambda: any(item.kind == 'fact' and item.status == 'active'
                                    for item in _memory_records(directory).records.values()))
    snapshot = client.get(root).json()
    asset = snapshot['assets'][0]
    active = next(item for item in _memory_records(directory).records.values()
                  if item.kind == 'fact' and item.status == 'active')
    assert active.evidence[0].assetRef.assetId == UUID(asset['id'])
    assert active.evidence[0].assetRef.fingerprint == asset['fingerprint']
    preview = client.post(root + '/asset-delete-preview', json={
        'assetIds': [asset['id']], 'clearHistory': True,
    }).json()
    assert preview['canDelete']
    deleted = client.post(root + '/commands', json={
        'type': 'asset.delete', 'commandId': str(uuid4()), 'projectId': str(pid),
        'payload': {'assetIds': [asset['id']], 'clearHistory': preview['clearsAllUndoRedo']},
        'expectedVersions': [{'objectType': 'asset', 'id': asset['id'], 'revision': asset['revision']}],
        'expectedPreview': preview['fingerprint'],
    }).json()
    assert deleted['status'] == 'applied', deleted
    before_next = client.get(root + '/memory').json()
    row = next(item for item in before_next['records'] if item['id'] == str(active.id))
    assert row['status'] == 'active' and row['validity'] == 'missing'
    assert _memory_records(directory).records[str(active.id)].status == 'active'

    async def simple(self, run):
        yield {'type': 'delta', 'text': 'ok'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', simple)
    _memory_turn(client, path, cid, 'continue after delete')
    assert _memory_wait(lambda: _memory_records(directory).records[str(active.id)].status == 'tombstone')
    after = client.get(root + '/memory').json()
    row = next(item for item in after['records'] if item['id'] == str(active.id))
    assert row['status'] == 'tombstone' and row['validity'] == 'missing'


def check_memory_conversation_delete_removes_journal_and_state_cursor(assistant, monkeypatch, tmp_path):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Delete {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    _memory_turn(client, path, cid, '记住：keep this project record')
    store = _memory_store(directory)
    assert _memory_wait(lambda: store.read_state() is not None and
                        cid in store.read_state().conversations and
                        store.journal_path(cid).is_file())
    records_before = _memory_records(directory).records
    assert records_before
    deleted = client.delete(path + f'/conversations/{cid}')
    assert deleted.status_code == 200, deleted.text
    assert not store.journal_path(cid).exists()
    state = store.read_state()
    assert cid not in state.conversations
    assert set(_memory_records(directory).records) == set(records_before)
    response = client.get(root + '/memory')
    assert response.status_code == 200
    assert {row['id'] for row in response.json()['records']} == {str(key) for key in records_before}


def check_memory_off_conversation_delete_leaves_existing_journal_untouched(assistant, monkeypatch, tmp_path):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Off Delete {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    _memory_turn(client, path, cid, '记住：keep this journal')
    store = _memory_store(directory)
    assert _memory_wait(lambda: store.read_state() is not None and
                        cid in store.read_state().conversations and
                        store.journal_path(cid).is_file() and
                        any(event.get('type') == 'extract' and event.get('conversationId') == str(cid)
                            for event in _memory_events(store)))
    before = {item.relative_to(store.directory).as_posix(): item.read_bytes()
              for item in store.directory.rglob('*') if item.is_file()}
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'off')
    deleted = client.delete(path + f'/conversations/{cid}')
    assert deleted.status_code == 200, deleted.text
    after = {item.relative_to(store.directory).as_posix(): item.read_bytes()
             for item in store.directory.rglob('*') if item.is_file()}
    assert after == before
    assert store.journal_path(cid).is_file()
    state = store.read_state()
    assert cid in state.conversations


def check_memory_shadow_reply_does_not_wait_for_the_memory_lock(assistant, monkeypatch, tmp_path):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Lock Reply {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    _seed_preference(directory, pid)
    store = _memory_store(directory)
    store.lock.acquire(timeout=0)
    try:
        started = time.monotonic()
        response = _memory_turn(client, path, cid, 'reply with held memory lock')
        elapsed = time.monotonic() - started
        reply = frames(response)[-1]['conversation']['messages'][-1]
        assert reply['status'] == 'complete'
        assert elapsed < 5
        assert not any(event.get('type') == 'shadow_envelope' for event in _memory_events(store))
    finally:
        store.lock.release()
    assert _memory_wait(lambda: any(
        event.get('type') == 'shadow_envelope' and event.get('records') == 1
        for event in _memory_events(store)
    ))


def check_memory_event_task_does_not_recreate_a_trashed_project(assistant, monkeypatch, tmp_path):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Trash Event {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    _seed_preference(directory, pid)
    store = _memory_store(directory)
    store.lock.acquire(timeout=0)
    try:
        response = _memory_turn(client, path, cid, 'reply with held memory lock')
        reply = frames(response)[-1]['conversation']['messages'][-1]
        assert reply['status'] == 'complete'
        time.sleep(0.2)
        assert not any(event.get('type') == 'shadow_envelope' for event in _memory_events(store))
        monkeypatch.setattr(recycle, 'recyclable', lambda path: False)
        monkeypatch.setattr(recycle, 'remove', lambda path, *, recoverable: shutil.rmtree(path))
        session = client.headers['X-OpenDirector-Session']
        assert client.delete('/api/creation/sessions/' + session).status_code == 200
        revision = client.get(root).json()['project']['revision']
        trashed = client.post(root + '/commands', json={
            'type': 'project.trash',
            'commandId': str(uuid4()),
            'projectId': str(pid),
            'payload': {},
            'expectedVersions': [{'objectType': 'project', 'id': str(pid), 'revision': revision}],
        })
        assert trashed.status_code == 200, trashed.text
        assert trashed.json()['status'] != 'rejected', trashed.text
        assert not directory.exists()
    finally:
        store.lock.release()
    time.sleep(0.3)
    assert not directory.exists()


def check_memory_conversation_delete_waits_for_memory_lock_without_holding_catalog_lock(
        assistant, monkeypatch, tmp_path):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Delete Lock {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    _seed_preference(directory, pid)
    store = _memory_store(directory)
    store.lock.acquire(timeout=0)
    pool = ThreadPoolExecutor()
    try:
        pending = pool.submit(client.delete, path + f'/conversations/{cid}')
        time.sleep(0.2)
        started = time.monotonic()
        draft = client.put(path + '/draft', json={'draft': 'Concurrent edit'})
        elapsed = time.monotonic() - started
        assert draft.status_code == 200, draft.text
        assert elapsed < 5
        assert not pending.done()
    finally:
        store.lock.release()
    deleted = pending.result(timeout=10)
    pool.shutdown()
    assert deleted.status_code == 200, deleted.text
    assert not store.journal_path(cid).exists()


def check_memory_off_does_not_compute_config_fingerprint(assistant, monkeypatch, tmp_path):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'off')
    from opendirector.agent import memory as agent_memory

    def forbidden(*args, **kwargs):
        raise AssertionError('fingerprint must not run when memory is off')

    monkeypatch.setattr(agent_memory, 'turn_config_fingerprint', forbidden)
    root = _memory_project(client, f'Memory Off Fingerprint {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, _ = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    response = _memory_turn(client, path, cid, 'off turn skips fingerprint')
    reply = frames(response)[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'complete'
    assert not (directory / 'memory').exists()


@pytest.mark.parametrize('mode', ['shadow', 'auto'])
@pytest.mark.parametrize('entry', ['memory', 'journal'])
def test_memory_invalid_sidecar_path_does_not_block_conversation_delete(
        assistant, monkeypatch, tmp_path, mode, entry):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', mode)
    root = _memory_project(client, f'Memory Delete Link {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, _ = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    target = tmp_path / f'outside-delete-{mode}-{entry}'
    target.mkdir()
    try:
        if entry == 'memory':
            (directory / 'memory').symlink_to(target, target_is_directory=True)
        else:
            (directory / 'memory').mkdir()
            (directory / 'memory' / 'journal').symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip('the platform does not create symbolic links for this user')
    deleted = client.delete(path + f'/conversations/{cid}')
    assert deleted.status_code == 200, deleted.text
    assert cid not in {item['id'] for item in deleted.json()['items']}
    assert list(target.iterdir()) == []


def test_memory_symlink_does_not_abort_turn(tmp_path_factory):
    for mode in ['shadow', 'auto']:
        tmp_path = tmp_path_factory.mktemp('case')
        with pytest.MonkeyPatch.context() as monkeypatch:
            with make_assistant_case(tmp_path, monkeypatch) as assistant:
                client, _, _ = assistant
                monkeypatch.setenv('OPENDIRECTOR_MEMORY', mode)
                root = _memory_project(client, f'Memory Symlink {uuid4().hex[:8]}')
                path = root + '/assistant'
                directory, _ = _memory_directory(tmp_path, root)
                cid = client.get(path).json()['conversationId']
                target = tmp_path / f'outside-{mode}'
                target.mkdir()
                (directory / 'memory').symlink_to(target, target_is_directory=True)
                response = _memory_turn(client, path, cid, f'continue with symlink {mode}')
                reply = frames(response)[-1]['conversation']['messages'][-1]
                assert reply['status'] == 'complete'
                assert list(target.iterdir()) == []


def test_memory_extraction_timeout_preempts_worker_without_late_writes(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_extraction_timeout_preempts_worker_without_late_writes(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_extraction_timeout_does_not_affect_reply(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_extraction_error_does_not_affect_reply(assistant, monkeypatch, tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_assistant_case(tmp_path, monkeypatch) as assistant:
            check_memory_extraction_skips_incomplete_turn_records(assistant, monkeypatch, tmp_path)


def check_memory_extraction_timeout_preempts_worker_without_late_writes(assistant, monkeypatch, tmp_path):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Preempt {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    _seed_preference(directory, pid)
    store = _memory_store(directory)
    from opendirector.agent import memory as agent_memory
    monkeypatch.setattr(agent_memory, 'EXTRACTION_TIMEOUT_SECONDS', 0.2)
    before = store.records_path.read_bytes()
    store.lock.acquire(timeout=0)
    try:
        started = time.monotonic()
        response = _memory_turn(client, path, cid, 'timeout while memory lock is held')
        elapsed = time.monotonic() - started
        reply = frames(response)[-1]['conversation']['messages'][-1]
        assert reply['status'] == 'complete'
        assert elapsed < 5
        time.sleep(0.5)
        assert store.records_path.read_bytes() == before
        assert not store.state_path.exists()
        assert store.read_journal(cid) == ([], False)
    finally:
        store.lock.release()
    assert _memory_wait(lambda: any(
        event.get('type') == 'extract_error' and event.get('error') == 'TimeoutError'
        for event in _memory_events(store)
    ))
    time.sleep(0.2)
    assert store.records_path.read_bytes() == before
    assert not store.state_path.exists()
    assert store.read_journal(cid) == ([], False)


def check_memory_extraction_timeout_does_not_affect_reply(assistant, monkeypatch, tmp_path):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Timeout {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    from opendirector.agent import memory as agent_memory
    monkeypatch.setattr(agent_memory, 'EXTRACTION_TIMEOUT_SECONDS', 0.005)

    def slow_memory(self, *args, **kwargs):
        time.sleep(0.05)
        return None

    monkeypatch.setattr(agent.Conversations, 'record_memory', slow_memory)
    response = _memory_turn(client, path, cid, 'plain timeout turn')
    reply = frames(response)[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'complete'
    store = _memory_store(directory)
    assert _memory_wait(lambda: any(
        event.get('type') == 'extract_error' and event.get('error') == 'TimeoutError'
        for event in _memory_events(store)
    ))


def check_memory_extraction_error_does_not_affect_reply(assistant, monkeypatch, tmp_path):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Error {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']
    from opendirector.agent import memory as agent_memory

    def explode(*args, **kwargs):
        raise RuntimeError('boom')

    monkeypatch.setattr(agent_memory, 'record_turn', explode)
    response = _memory_turn(client, path, cid, 'plain error turn')
    reply = frames(response)[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'complete'
    store = _memory_store(directory)
    assert _memory_wait(lambda: any(
        event.get('type') == 'extract_error'
        and 'RuntimeError: boom' in event.get('error', '')
        for event in _memory_events(store)
    ))


def check_memory_extraction_skips_incomplete_turn_records(assistant, monkeypatch, tmp_path):
    client, _, _ = assistant
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = _memory_project(client, f'Memory Incomplete {uuid4().hex[:8]}')
    path = root + '/assistant'
    directory, pid = _memory_directory(tmp_path, root)
    cid = client.get(path).json()['conversationId']

    async def interrupted(self, run):
        yield {'type': 'delta', 'text': 'partial'}
        raise RuntimeError('stream failed')

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', interrupted)
    response = _memory_turn(client, path, cid, '记住：must not extract')
    reply = frames(response)[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'interrupted'
    store = _memory_store(directory)
    assert _memory_wait(lambda: store.read_state() is not None and
                        cid in store.read_state().conversations)
    journal, corrupt = store.read_journal(cid)
    assert not corrupt and len(journal) == 1 and journal[0].status == 'interrupted'
    assert store.read_versions() == ([], False)
    assert store.read_state().counts.active == 0
    assert store.read_state().counts.candidate == 0


def _upload_image_asset(client, base, name, size=(64, 48), color='red'):
    from io import BytesIO
    from PIL import Image
    buffer = BytesIO()
    Image.new('RGB', size, color).save(buffer, format='PNG')
    raw = buffer.getvalue()
    handle = str(uuid4())
    uploaded = client.put(base + '/uploads/' + handle, content=raw,
                          headers={'X-Asset-Name': name})
    assert uploaded.status_code == 200, uploaded.text
    imported = client.post(base + '/commands', json={'type': 'asset.import',
        'commandId': str(uuid4()), 'projectId': base.rsplit('/', 1)[-1],
        'payload': {'uploadHandle': handle, 'name': name, 'expectedKind': 'image'}})
    assert imported.status_code == 200, imported.text
    return imported.json()['changed'][0]['id'], raw


def test_attachment_turn_audits_metadata_without_persisting_image_bytes(tmp_path, monkeypatch):
    from base64 import b64encode
    from opendirector.agent import timing as agent_timing
    from opendirector.infrastructure.model_configs import ModelConfigs

    with make_assistant_case(tmp_path, monkeypatch) as assistant:
        client, _, _ = assistant
        monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
        monkeypatch.setenv('OPENDIRECTOR_IMAGE_ATTACHMENTS', 'on')
        root = _memory_project(client, f'Attachment Audit {uuid4().hex[:8]}')
        path = root + '/assistant'
        directory, pid = _memory_directory(tmp_path, root)
        store = _memory_store(directory)
        _seed_preference(directory, pid)
        cid = client.get(path).json()['conversationId']
        vision_id, text_id = str(uuid4()), str(uuid4())
        base_config = {'kind': 'agent', 'url': 'http://models.test/v1', 'connectionType': 'api',
                       'protocol': 'openai', 'authMode': 'none', 'apiKey': ''}
        vision = {**base_config, 'id': vision_id, 'modelId': 'vision-model',
                  'inputModalities': ['text', 'image']}
        plain = {**base_config, 'id': text_id, 'modelId': 'text-model',
                 'inputModalities': ['text']}
        monkeypatch.setattr(ModelConfigs, 'resolve',
                            lambda self, config_id, kind, *, include_harness=True: dict(
                                vision if str(config_id) == vision_id else plain))
        captured = []

        async def capture_stream(self, run):
            captured.append({
                'attachments': run.image_attachments,
                'capability': run.image_capability,
                'fingerprint': run.config_fingerprint,
                'messages': [dict(item) for item in run.messages],
                'encoded': [item.base64() for item in run.image_attachments],
            })
            yield {'type': 'delta', 'text': 'ok'}

        monkeypatch.setattr(agent.AgentRuntimes, 'stream', capture_stream)
        assets = []
        raw_images = []
        for index, color in enumerate(('red', 'green', 'blue')):
            asset_id, raw = _upload_image_asset(client, root, f'image-{index}.png', color=color)
            assets.append(asset_id)
            raw_images.append(raw)

        turn_id = str(uuid4())
        _memory_turn(client, path, cid, 'three references', modelId=vision_id,
                     assets=assets, turn_id=turn_id)
        run = captured[-1]
        assert [item.asset_id for item in run['attachments']] == assets[:2]
        assert len(run['encoded']) == 2
        timing = agent_timing.read(directory, turn_id)
        assert timing is not None
        memory_audit = timing['memory']
        assert memory_audit['mode'] == 'auto'
        assert memory_audit['capability']['reason'] == 'image_input_ready'
        assert memory_audit['runtime'] == 'default' and memory_audit['model'] == 'vision-model'
        assert memory_audit['configFingerprint'] == run['fingerprint']
        assert memory_audit['cardCount'] == 3
        assert [item['assetId'] for item in memory_audit['cards']] == sorted(assets)
        assert all(item['status'] == 'current' for item in memory_audit['cards'])
        assert memory_audit['envelope']['version'] and memory_audit['envelope']['bytes'] > 0
        assert memory_audit['fallbackReason'] == 'image_attachment_limit'
        attachment_audit = timing['attachment']
        assert attachment_audit['enabled'] is True
        assert attachment_audit['reason'] == 'image_input_ready'
        assert attachment_audit['selectedCount'] == 2 and attachment_audit['candidateCount'] == 3
        assert [item['assetId'] for item in attachment_audit['omitted']] == [assets[2]]
        assert attachment_audit['omitted'][0]['reason'] == 'image_attachment_limit'
        assert attachment_audit['totalBytes'] == sum(item.bytes for item in run['attachments'])
        assert timing['summary']['contextBudget']['reserve'] >= attachment_audit['reserveBytes']
        assert memory_audit['budget']['attachmentReserve'] == attachment_audit['reserveBytes']

        leak_needles = [b64encode(raw).decode('ascii') for raw in raw_images] + list(run['encoded'])
        persisted = [
            (directory / 'agent-runs' / 'timing' / f'{turn_id}.json').read_text(encoding='utf-8'),
            (directory / 'agent-runs' / 'conversations' / 'streams' / f'{cid}.jsonl').read_text(encoding='utf-8'),
            json.dumps([event for event in _memory_events(store)], ensure_ascii=False),
        ]
        memory_dir = store.directory
        if memory_dir.is_dir():
            persisted.extend(item.read_text(encoding='utf-8', errors='replace')
                             for item in memory_dir.rglob('*') if item.is_file())
        for text in persisted:
            assert 'data:image' not in text
            assert not any(needle and needle in text for needle in leak_needles)

        rejected_turn = str(uuid4())
        _memory_turn(client, path, cid, 'plain model with image', modelId=text_id,
                     assets=[assets[0]], turn_id=rejected_turn)
        rejected = captured[-1]
        assert rejected['attachments'] == ()
        rejected_timing = agent_timing.read(directory, rejected_turn)
        assert rejected_timing['attachment']['enabled'] is True
        assert rejected_timing['attachment']['reason'] == 'image_input_model_unsupported'
        assert rejected_timing['attachment']['selectedCount'] == 0
        assert rejected_timing['attachment']['omitted'][0]['reason'] == 'image_input_model_unsupported'
        assert rejected_timing['memory']['fallbackReason'] == 'image_input_model_unsupported'
        assert 'Referenced project assets:' in rejected['messages'][-1]['content']



def test_attachment_content_verification_failure_emits_no_image_part(tmp_path, monkeypatch):
    from io import BytesIO
    from PIL import Image
    from opendirector.agent import timing as agent_timing
    from opendirector.infrastructure.model_configs import ModelConfigs

    with make_assistant_case(tmp_path, monkeypatch) as assistant:
        client, _, _ = assistant
        monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
        monkeypatch.setenv('OPENDIRECTOR_IMAGE_ATTACHMENTS', 'on')
        root = _memory_project(client, f'Attachment Verify {uuid4().hex[:8]}')
        path = root + '/assistant'
        directory, pid = _memory_directory(tmp_path, root)
        _seed_preference(directory, pid)
        cid = client.get(path).json()['conversationId']
        vision_id = str(uuid4())
        vision = {'id': vision_id, 'kind': 'agent', 'modelId': 'vision-model',
                  'url': 'http://models.test/v1', 'connectionType': 'api', 'protocol': 'openai',
                  'authMode': 'none', 'apiKey': '', 'inputModalities': ['text', 'image']}
        monkeypatch.setattr(ModelConfigs, 'resolve',
                            lambda self, config_id, kind, *, include_harness=True: dict(vision))
        captured = []

        async def capture_stream(self, run):
            captured.append({
                'attachments': run.image_attachments,
                'messages': [dict(item) for item in run.messages],
            })
            yield {'type': 'delta', 'text': 'ok'}

        monkeypatch.setattr(agent.AgentRuntimes, 'stream', capture_stream)
        asset_id, original = _upload_image_asset(client, root, 'verified.png', color='red')
        buffer = BytesIO()
        Image.new('RGB', (64, 48), 'blue').save(buffer, format='PNG')
        tampered = buffer.getvalue()
        assert tampered != original
        (directory / 'assets' / asset_id).write_bytes(tampered)

        turn_id = str(uuid4())
        _memory_turn(client, path, cid, 'use tampered reference', modelId=vision_id,
                     assets=[asset_id], turn_id=turn_id)
        run = captured[-1]
        assert run['attachments'] == ()
        assert 'image_url' not in json.dumps(run['messages'], ensure_ascii=False)
        timing = agent_timing.read(directory, turn_id)
        assert timing['attachment']['reason'] == 'image_input_ready'
        assert timing['attachment']['selectedCount'] == 0
        assert len(timing['attachment']['omitted']) == 1
        omitted = timing['attachment']['omitted'][0]
        assert omitted['assetId'] == asset_id
        assert omitted['status'] == 'omitted'
        assert omitted['reason'] == 'image_attachment_verify_failed'
        assert timing['memory']['fallbackReason'] == 'image_attachment_verify_failed'
        assert timing['attachment']['totalBytes'] == 0


def test_attachment_budget_omits_deterministically_and_off_keeps_baseline(tmp_path, monkeypatch):
    from opendirector.agent import timing as agent_timing
    from opendirector.infrastructure.model_configs import ModelConfigs

    with make_assistant_case(tmp_path, monkeypatch) as assistant:
        client, _, _ = assistant
        monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'off')
        monkeypatch.setenv('OPENDIRECTOR_IMAGE_ATTACHMENTS', 'off')
        root = _memory_project(client, f'Attachment Off {uuid4().hex[:8]}')
        path = root + '/assistant'
        directory, _ = _memory_directory(tmp_path, root)
        cid = client.get(path).json()['conversationId']
        vision_id = str(uuid4())
        vision = {'id': vision_id, 'kind': 'agent', 'modelId': 'vision-model',
                  'url': 'http://models.test/v1', 'connectionType': 'api', 'protocol': 'openai',
                  'authMode': 'none', 'apiKey': '', 'inputModalities': ['text', 'image']}
        monkeypatch.setattr(ModelConfigs, 'resolve',
                            lambda self, config_id, kind, *, include_harness=True: dict(vision))
        captured = []

        async def capture_stream(self, run):
            captured.append((run.image_attachments, [dict(item) for item in run.messages]))
            yield {'type': 'delta', 'text': 'ok'}

        monkeypatch.setattr(agent.AgentRuntimes, 'stream', capture_stream)
        asset_id, _raw = _upload_image_asset(client, root, 'off.png', size=(512, 512))
        off_turn = str(uuid4())
        _memory_turn(client, path, cid, 'off baseline', modelId=vision_id,
                     assets=[asset_id], turn_id=off_turn)
        assert captured[-1][0] == ()
        off_timing = agent_timing.read(directory, off_turn)
        assert set(off_timing) == {'summary', 'calls'}
        assert 'memory' not in off_timing and 'attachment' not in off_timing

        from io import BytesIO
        from PIL import Image
        import os
        buffer = BytesIO()
        Image.frombytes('RGB', (512, 512), os.urandom(512 * 512 * 3)).save(buffer, format='PNG')
        handle = str(uuid4())
        assert client.put(root + '/uploads/' + handle, content=buffer.getvalue(),
                          headers={'X-Asset-Name': 'noise.png'}).status_code == 200
        imported = client.post(root + '/commands', json={'type': 'asset.import',
            'commandId': str(uuid4()), 'projectId': root.rsplit('/', 1)[-1],
            'payload': {'uploadHandle': handle, 'name': 'noise.png', 'expectedKind': 'image'}})
        assert imported.status_code == 200, imported.text
        noise_id = imported.json()['changed'][0]['id']
        monkeypatch.setenv('OPENDIRECTOR_IMAGE_ATTACHMENTS', 'on')
        monkeypatch.setenv('OPENDIRECTOR_CONTEXT_BUDGET_BYTES', '16384')
        budget_turn = str(uuid4())
        _memory_turn(client, path, cid, 'budgeted image', modelId=vision_id,
                     assets=[noise_id], turn_id=budget_turn)
        assert captured[-1][0] == ()
        budget_timing = agent_timing.read(directory, budget_turn)
        assert budget_timing['attachment']['enabled'] is True
        assert budget_timing['attachment']['configFingerprint'].startswith('sha256:')
        assert budget_timing['attachment']['selectedCount'] == 0
        assert budget_timing['attachment']['omitted'][0]['reason'] == 'image_attachment_budget'
        assert budget_timing['attachment']['reason'] == 'image_attachment_budget'
        assert budget_timing['summary']['contextBudget']['limit'] == 16384

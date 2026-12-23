import asyncio
import json
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from capabilities import requires_posix
from fastapi.testclient import TestClient
from opendirector.agent.cli_transport import start_server
from opendirector.agent.gateway import ToolResult, wait_outcome
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api import agent
from opendirector_api.main import create_app
from PIL import Image

# Assistant revision

# Tests for editing and resending a stopped user turn (#375).
#
# Covered behaviours follow the agreed design:
#
# * ``revisionOf`` links a new turn back to the turn it replaces; the active path
#   is derived by following that chain, not by slicing ``messages`` positionally.
# * ``expectedRevision`` guards concurrent writes inside the same transaction.
# * A revision carries a snapshot of the original turn's accepted jobs.


def frames(response):
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


async def empty_skills(*args):
    return []


@pytest.fixture
def tool_emitted():
    return threading.Event()


@pytest.fixture
def assistant(tmp_path, monkeypatch, tool_emitted):
    with new_assistant(tmp_path, monkeypatch, tool_emitted) as opened:
        yield opened


@contextmanager
def new_assistant(tmp_path, monkeypatch, tool_emitted):
    contexts = []
    release = threading.Event()

    async def stream(self, run):
        contexts.append(run.messages)
        yield {'type': 'tool', 'id': 'call-known', 'name': 'run_command', 'status': 'complete'}
        tool_emitted.set()
        while not release.is_set():
            import asyncio
            await asyncio.sleep(0.01)
        yield {'type': 'delta', 'text': 'REVISED-ATTEMPT' if len(contexts) > 1 else 'FIRST-ATTEMPT'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)
    from opendirector.infrastructure.model_configs import ModelConfigs
    config = {'id': str(uuid4()), 'modelId': 'test-model', 'kind': 'agent', 'url': 'http://models.test/v1',
              'connectionType': 'api', 'protocol': 'openai', 'authMode': 'none', 'apiKey': ''}
    monkeypatch.setattr(ModelConfigs, 'resolve', lambda *args, include_harness=True: dict(config))
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
        'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}) as client:
        pid = str(uuid4())
        root = f'/api/creation/projects/{pid}'
        assert client.post(root + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': '修订'}}).status_code == 200
        assert client.post(root + '/open').status_code == 200
        yield client, root + '/assistant', contexts, release


def open_turn(client, path, conversation_id, text, *, revision_of=None, assets=()):
    """Send a turn without waiting for its reply, and return (thread, turn id)."""
    body = {'id': str(uuid4()), 'runtime': 'default', 'conversationId': conversation_id, 'text': text}
    if revision_of is not None:
        body['revisionOf'] = revision_of
    if assets:
        body['assets'] = list(assets)
    captured = {}

    def run():
        captured['response'] = client.post(path + '/turns', json=body)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while time.time() < deadline:
        state = client.get(path).json()
        streaming = [message for message in state['messages'] if message.get('status') == 'streaming']
        if streaming:
            break
        time.sleep(0.02)
    turn = body['id']
    return thread, turn, captured


def finish(client, path, thread, turn, captured):
    assert client.post(f'{path}/turns/{turn}/stop').status_code == 200
    thread.join(timeout=10)
    assert not thread.is_alive(), 'the stopped turn did not end'
    return captured['response']


def error_of(response):
    ends = [frame for frame in frames(response) if frame['type'] == 'end']
    assert ends, response.text
    return ends[-1]['error']


def conversation(client, path):
    response = client.get(path)
    assert response.status_code == 200, response.text
    return response.json()


def test_revised_attempt_replaces_the_stopped_turn_on_the_active_path(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with new_assistant(tmp_path, monkeypatch, threading.Event()) as assistant:
            check_revised_attempt_replaces_the_stopped_turn_on_the_active_path(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with new_assistant(tmp_path, monkeypatch, threading.Event()) as assistant:
            check_a_turn_that_is_not_the_newest_cannot_be_revised(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with new_assistant(tmp_path, monkeypatch, threading.Event()) as assistant:
            check_a_turn_cannot_be_revised_twice(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with new_assistant(tmp_path, monkeypatch, threading.Event()) as assistant:
            check_the_revised_attempt_keeps_attachments_of_the_edited_message(assistant)


def check_revised_attempt_replaces_the_stopped_turn_on_the_active_path(assistant):
    client, path, contexts, release = assistant
    active = conversation(client, path)['conversationId']
    thread, original, captured = open_turn(client, path, active, 'OLD-标记')
    finish(client, path, thread, original, captured)
    assert conversation(client, path)['messages'][-1]['status'] == 'stopped'

    release.set()
    revised = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'NEW-标记', 'revisionOf': original})
    assert revised.status_code == 200, revised.text
    assert error_of(revised) is None, error_of(revised)

    seen = json.dumps(contexts[-1], ensure_ascii=False)
    assert 'NEW-标记' in seen
    assert 'OLD-标记' not in seen, 'the replaced request must leave the active path'

    saved = conversation(client, path)
    assert [message['id'] for message in saved['messages']].count(original) == 1, \
        'the stopped turn is kept for history, not rewritten'
    assert saved['messages'][-2].get('revisionOf') == original
    again = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'third'})
    assert error_of(again) is None, error_of(again)
    later = json.dumps(contexts[-1], ensure_ascii=False)
    assert 'third' in later
    assert 'OLD-标记' not in later


def test_revision_of_an_unrelated_turn_is_rejected(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with new_assistant(tmp_path, monkeypatch, threading.Event()) as assistant:
            check_revision_of_an_unrelated_turn_is_rejected(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with new_assistant(tmp_path, monkeypatch, threading.Event()) as assistant:
            check_expected_revision_blocks_a_concurrent_write(assistant)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        tool_emitted = threading.Event()
        with new_assistant(tmp_path, monkeypatch, tool_emitted) as assistant:
            check_revision_snapshots_the_stopped_turns_tool_records(assistant, tool_emitted)
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with new_assistant(tmp_path, monkeypatch, threading.Event()) as assistant:
            check_the_revision_survives_reloading_the_conversation(assistant)


def check_revision_of_an_unrelated_turn_is_rejected(assistant):
    client, path, contexts, release = assistant
    release.set()
    active = conversation(client, path)['conversationId']
    assert error_of(client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'seed'})) is None
    response = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'x', 'revisionOf': str(uuid4())})
    assert response.status_code == 200, response.text
    assert error_of(response), 'an unknown turn cannot be revised'


def check_a_turn_that_is_not_the_newest_cannot_be_revised(assistant):
    client, path, contexts, release = assistant
    release.set()
    active = conversation(client, path)['conversationId']
    for text in ('first', 'second'):
        assert error_of(client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
            'conversationId': active, 'text': text})) is None
    first = [message for message in conversation(client, path)['messages'] if message['role'] == 'user'][0]['id']
    response = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'too late', 'revisionOf': first})
    assert response.status_code == 200, response.text
    assert error_of(response), 'only the newest turn can be revised'


def check_a_turn_cannot_be_revised_twice(assistant):
    client, path, contexts, release = assistant
    active = conversation(client, path)['conversationId']
    thread, original, captured = open_turn(client, path, active, 'OLD-标记')
    finish(client, path, thread, original, captured)

    release.set()
    first = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'NEW-标记', 'revisionOf': original})
    assert error_of(first) is None, error_of(first)
    again = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'NEW-again', 'revisionOf': original})
    assert again.status_code == 200, again.text
    assert error_of(again), 'a turn can only be revised once'


def check_expected_revision_blocks_a_concurrent_write(assistant):
    client, path, contexts, release = assistant
    release.set()
    active = conversation(client, path)['conversationId']
    assert error_of(client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'seed'})) is None
    revision = conversation(client, path)['revision']

    fresh = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'second', 'expectedRevision': revision})
    assert error_of(fresh) is None, error_of(fresh)
    stale = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'third', 'expectedRevision': revision})
    assert stale.status_code == 200, stale.text
    assert error_of(stale), 'a stale expectedRevision must not overwrite'


def check_revision_snapshots_the_stopped_turns_tool_records(assistant, tool_emitted):
    client, path, contexts, release = assistant
    active = conversation(client, path)['conversationId']
    thread, original, captured = open_turn(client, path, active, 'OLD-标记')
    assert tool_emitted.wait(5)
    finish(client, path, thread, original, captured)
    assert conversation(client, path)['messages'][-1]['status'] == 'stopped'

    release.set()
    revised = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'NEW-标记', 'revisionOf': original})
    assert error_of(revised) is None, error_of(revised)
    new_turn = frames(revised)[0]['conversation']['messages'][-2]
    assert new_turn.get('inheritedJobs'), 'the snapshot is written together with the new turn'
    assert [job['callId'] for job in new_turn['inheritedJobs']] == ['call-known']
    from uuid import UUID
    expected = str(agent.agent_command_id(UUID(original), 'call-known'))
    assert [job['commandId'] for job in new_turn['inheritedJobs']] == [expected]


def test_revision_resolves_legacy_non_job_cli_receipt_for_inherited_jobs(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        tool_emitted = threading.Event()
        with new_assistant(tmp_path, monkeypatch, tool_emitted) as assistant:
            check_revision_resolves_legacy_non_job_cli_receipt_for_inherited_jobs(assistant, monkeypatch, tool_emitted)
    check_inherited_jobs_cli_operation_id_uses_the_operation_uuid()
    check_inherited_jobs_resolves_legacy_non_job_cli_command_id_from_receipts()
    check_inherited_jobs_resolves_the_job_receipt_by_call_id()


def check_revision_resolves_legacy_non_job_cli_receipt_for_inherited_jobs(assistant, monkeypatch, tool_emitted):
    import asyncio
    from uuid import UUID

    client, path, contexts, release = assistant
    active = conversation(client, path)['conversationId']
    operation_id = uuid4()
    call_id = f'cli:{operation_id}'

    async def stream(self, run):
        yield {'type': 'tool', 'id': call_id, 'name': 'opendirector asset write-text', 'status': 'complete'}
        tool_emitted.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        yield {'type': 'delta', 'text': 'ok'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    thread, original, captured = open_turn(client, path, active, 'OLD')
    assert tool_emitted.wait(5)
    finish(client, path, thread, original, captured)
    root = path.removesuffix('/assistant')
    pid = root.rsplit('/', 1)[-1]
    legacy = str(agent.agent_command_id(UUID(original), call_id))
    created = client.post(root + '/commands', json={
        'type': 'asset.writeText', 'projectId': pid, 'commandId': legacy,
        'payload': {'name': 'legacy.md', 'text': 'old'},
    })
    assert created.status_code == 200, created.text
    release.set()
    revised = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'NEW', 'revisionOf': original})
    assert error_of(revised) is None, error_of(revised)
    new_turn = frames(revised)[0]['conversation']['messages'][-2]
    assert new_turn['inheritedJobs'] == [{
        'commandId': legacy, 'callId': call_id,
        'name': 'opendirector asset write-text', 'jobId': None,
    }]


def check_inherited_jobs_cli_operation_id_uses_the_operation_uuid():
    from types import SimpleNamespace
    from uuid import UUID

    turn = str(uuid4())
    reply_id = str(agent.uuid5(UUID(turn), 'assistant'))
    operation_id = uuid4()
    call_id = f'cli:{operation_id}'
    messages = [
        {'id': turn, 'role': 'user', 'text': 'OLD'},
        {'id': reply_id, 'role': 'assistant', 'status': 'stopped',
         'tools': [{'id': call_id, 'name': 'opendirector generation submit', 'status': 'complete'}]},
    ]
    job = SimpleNamespace(id=uuid4(), agentRunId=turn, agentCallId=call_id, status='succeeded',
                          asset=None, errorDetails=None)
    [item] = agent.inherited_jobs(messages, turn, [job])
    assert item['callId'] == call_id
    assert item['commandId'] == str(operation_id)
    assert item['jobId'] == str(job.id)


def check_inherited_jobs_resolves_legacy_non_job_cli_command_id_from_receipts():
    from uuid import UUID

    turn = str(uuid4())
    reply_id = str(agent.uuid5(UUID(turn), 'assistant'))
    operation_id = uuid4()
    call_id = f'cli:{operation_id}'
    messages = [
        {'id': turn, 'role': 'user', 'text': 'OLD'},
        {'id': reply_id, 'role': 'assistant', 'status': 'stopped',
         'tools': [{'id': call_id, 'name': 'opendirector asset write-text', 'status': 'complete'}]},
    ]
    legacy = str(agent.agent_command_id(UUID(turn), call_id))
    [old] = agent.inherited_jobs(messages, turn, [], receipt_ids={legacy})
    assert old == {'commandId': legacy, 'callId': call_id,
                   'name': 'opendirector asset write-text', 'jobId': None}
    [current] = agent.inherited_jobs(messages, turn, [], receipt_ids={str(operation_id)})
    assert current['commandId'] == str(operation_id) and current['jobId'] is None


def check_inherited_jobs_resolves_the_job_receipt_by_call_id():
    """The snapshot carries the idempotency key and, when one exists, the job."""
    from types import SimpleNamespace
    from uuid import UUID

    turn = str(uuid4())
    reply_id = str(agent.uuid5(UUID(turn), 'assistant'))
    messages = [
        {'id': turn, 'role': 'user', 'text': 'OLD'},
        {'id': reply_id, 'role': 'assistant', 'status': 'stopped',
         'tools': [{'id': 'call-done', 'name': 'generate', 'status': 'running'},
                   {'id': 'call-lost', 'name': 'generate', 'status': 'failed'}]},
    ]
    job = SimpleNamespace(id=uuid4(), agentRunId=turn, agentCallId='call-done', status='succeeded',
                          asset=None, errorDetails=None)
    snapshot = agent.inherited_jobs(messages, turn, [job])

    done = next(item for item in snapshot if item['callId'] == 'call-done')
    lost = next(item for item in snapshot if item['callId'] == 'call-lost')
    assert done['jobId'] == str(job.id)
    assert done['commandId'] == str(agent.agent_command_id(UUID(turn), 'call-done'))
    assert lost['jobId'] is None
    assert lost['commandId'] == str(agent.agent_command_id(UUID(turn), 'call-lost'))
    for item in snapshot:
        assert set(item) == {'commandId', 'callId', 'name', 'jobId'}, item


@pytest.mark.parametrize('endpoint', ['turns', 'messages'])
def test_revision_after_restart_accepts_the_interrupted_reply(tmp_path, monkeypatch, tool_emitted, endpoint):
    original = str(uuid4())
    with new_assistant(tmp_path, monkeypatch, tool_emitted) as (client, path, contexts, release):
        root = path.removesuffix('/assistant')
        pid = UUID(root.rsplit('/', 1)[-1])
        store = agent.Conversations(CreationProjects(LocalProjects(tmp_path)))
        store.update(pid, client.headers['X-OpenDirector-Session'], begin={
            'id': original, 'role': 'user', 'text': 'Old request', 'status': 'complete',
            'mode': 'ask', 'runtime': 'default', 'model': 'test-model',
        })
    release.set()
    with TestClient(create_app(LocalProjects(tmp_path)), headers=client.headers) as reopened:
        reopened.post(root + '/open').raise_for_status()
        state = store.index(store.path(pid), pid).get()
        assert state['messages'][-1]['status'] == 'streaming'
        response = reopened.post(f'{path}/{endpoint}', json={
            'id': str(uuid4()), 'mode': 'ask', 'text': 'New request', 'revisionOf': original,
            'conversationId': state['conversationId'], 'expectedRevision': state.get('revision', 0),
        })
        assert response.status_code == 200, response.text
        assert error_of(response) is None
        _, previous, revised, reply = store.update(pid)['messages']
        assert previous['status'] == 'interrupted'
        assert revised['revisionOf'] == original and reply['status'] == 'complete'
        assert len(contexts) == 1 and 'Old request' not in json.dumps(contexts[0])


@pytest.mark.parametrize('endpoint', ['turns', 'messages'])
def test_a_running_turn_rejects_a_concurrent_submission(assistant, endpoint):
    """A second submit while a turn is running is refused before it streams."""
    client, path, contexts, release = assistant
    active = conversation(client, path)['conversationId']
    thread, original, captured = open_turn(client, path, active, 'OLD-标记')
    try:
        blocked = client.post(f'{path}/{endpoint}', json={'id': str(uuid4()), 'runtime': 'default',
            'conversationId': active, 'text': 'concurrent', 'revisionOf': original})
        assert blocked.status_code == 409, blocked.text
    finally:
        finish(client, path, thread, original, captured)
    texts = [message.get('text') for message in conversation(client, path)['messages']]
    assert 'concurrent' not in texts


def check_the_revision_survives_reloading_the_conversation(assistant):
    """Both attempts stay inspectable; the active path still excludes the old one."""
    client, path, contexts, release = assistant
    active = conversation(client, path)['conversationId']
    thread, original, captured = open_turn(client, path, active, 'OLD-标记')
    finish(client, path, thread, original, captured)
    release.set()
    revised_id = str(uuid4())
    revised = client.post(path + '/turns', json={'id': revised_id, 'runtime': 'default',
        'conversationId': active, 'text': 'NEW-标记', 'revisionOf': original})
    assert error_of(revised) is None, error_of(revised)

    reloaded = conversation(client, path)
    users = [message for message in reloaded['messages'] if message['role'] == 'user']
    assert [message['text'] for message in users] == ['OLD-标记', 'NEW-标记']
    assert next(message for message in users if message['id'] == revised_id)['revisionOf'] == original
    assert reloaded['revision'] == conversation(client, path)['revision']


def check_the_revised_attempt_keeps_attachments_of_the_edited_message(assistant):
    client, path, contexts, release = assistant
    active = conversation(client, path)['conversationId']
    base = path.removesuffix('/assistant')
    image = BytesIO()
    Image.new('RGB', (5, 4), 'purple').save(image, format='PNG')
    handle = str(uuid4())
    assert client.put(base + '/uploads/' + handle, content=image.getvalue(),
        headers={'X-Asset-Name': 'keep.png'}).status_code == 200
    imported = client.post(base + '/commands', json={'type': 'asset.import',
        'commandId': str(uuid4()), 'projectId': base.rsplit('/', 1)[-1],
        'payload': {'uploadHandle': handle, 'name': 'keep.png', 'expectedKind': 'image'}})
    assert imported.status_code == 200, imported.text
    asset = imported.json()['changed'][0]['id']

    thread, original, captured = open_turn(client, path, active, 'OLD-标记', assets=[asset])
    finish(client, path, thread, original, captured)
    assert conversation(client, path)['messages'][-1]['status'] == 'stopped'
    assert conversation(client, path)['messages'][-2]['assets'][0]['id'] == asset

    release.set()
    revised = client.post(path + '/turns', json={'id': str(uuid4()), 'runtime': 'default',
        'conversationId': active, 'text': 'NEW-标记', 'revisionOf': original,
        'assets': [asset]})
    assert error_of(revised) is None, error_of(revised)
    new_turn = frames(revised)[0]['conversation']['messages'][-2]
    assert [item['id'] for item in new_turn.get('assets') or []] == [asset]
    assert asset in json.dumps(contexts[-1], ensure_ascii=False)


# Wait outcome

# A completed wait records what it observed, not only that the call succeeded.
#
# Issue #449 counted 939 complete job queries for jobs that were still queued or
# running. The record's status stays the transport outcome; waitOutcome carries
# the business states the wait saw, so a timed-out window is distinguishable
# from a settled one in the saved record.


def test_job_wait_outcome_distinguishes_all_timeout_any_satisfied_and_zero_duration():
    check_job_wait_outcome_distinguishes_all_timeout_any_satisfied_and_zero_duration()
    check_canvas_wait_outcome_and_non_waits()


def check_job_wait_outcome_distinguishes_all_timeout_any_satisfied_and_zero_duration():
    mixed = {'jobs': [{'status': 'succeeded'}, {'status': 'running'}], 'terminal': False}
    all_expired = wait_outcome('query', {'type': 'job.status', 'waitSeconds': 60, 'until': 'all'}, mixed)
    assert all_expired == {
        'kind': 'job.status',
        'settled': False,
        'satisfied': False,
        'until': 'all',
        'waitSeconds': 60,
        'statuses': {'succeeded': 1, 'running': 1},
    }

    any_satisfied = wait_outcome('query', {'type': 'job.status', 'waitSeconds': 60, 'until': 'any'}, mixed)
    assert any_satisfied == {
        'kind': 'job.status',
        'settled': False,
        'satisfied': True,
        'until': 'any',
        'waitSeconds': 60,
        'statuses': {'succeeded': 1, 'running': 1},
    }

    any_expired = wait_outcome(
        'query',
        {'type': 'job.status', 'waitSeconds': 60, 'until': 'any'},
        {'jobs': [{'status': 'running'}, {'status': 'queued'}], 'terminal': False},
    )
    assert any_expired['satisfied'] is False and any_expired['until'] == 'any'

    zero_duration = wait_outcome('query', {'type': 'job.status', 'waitSeconds': 0}, mixed)
    assert zero_duration == {
        'kind': 'job.status',
        'settled': False,
        'satisfied': True,
        'until': 'all',
        'waitSeconds': 0,
        'statuses': {'succeeded': 1, 'running': 1},
    }

    string_duration = wait_outcome('query', {'type': 'job.status', 'waitSeconds': '1', 'until': 'all'}, mixed)
    assert string_duration == {
        'kind': 'job.status',
        'settled': False,
        'satisfied': False,
        'until': 'all',
        'waitSeconds': 1.0,
        'statuses': {'succeeded': 1, 'running': 1},
    }
    assert string_duration == wait_outcome('query', {'type': 'job.status', 'waitSeconds': 1, 'until': 'all'}, mixed)
    assert wait_outcome('query', {'type': 'job.status', 'waitSeconds': '0'}, mixed) == zero_duration

    omitted_duration = wait_outcome('query', {'type': 'job.status'}, mixed)
    assert omitted_duration == zero_duration

    settled = {'jobs': [{'status': 'failed'}, {'status': 'succeeded'}], 'terminal': True}
    assert wait_outcome('query', {'type': 'job.status', 'waitSeconds': 60}, settled) == {
        'kind': 'job.status',
        'settled': True,
        'satisfied': True,
        'until': 'all',
        'waitSeconds': 60,
        'statuses': {'failed': 1, 'succeeded': 1},
    }
    assert wait_outcome('query', {'type': 'job.status', 'waitSeconds': 60}, {'jobs': [], 'terminal': True}) == {
        'kind': 'job.status',
        'settled': True,
        'satisfied': True,
        'until': 'all',
        'waitSeconds': 60,
        'statuses': {},
    }


def check_canvas_wait_outcome_and_non_waits():
    assert wait_outcome('query', {'type': 'canvas.status', 'waitSeconds': 30}, {'status': 'running'}) == {
        'kind': 'canvas.status',
        'settled': False,
        'satisfied': False,
        'waitSeconds': 30,
        'status': 'running',
    }
    assert wait_outcome('query', {'type': 'canvas.status', 'waitSeconds': '1'}, {'status': 'running'}) == {
        'kind': 'canvas.status',
        'settled': False,
        'satisfied': False,
        'waitSeconds': 1.0,
        'status': 'running',
    }
    assert wait_outcome('query', {'type': 'canvas.status', 'waitSeconds': 0}, {'status': 'running'}) == {
        'kind': 'canvas.status',
        'settled': False,
        'satisfied': True,
        'waitSeconds': 0,
        'status': 'running',
    }
    assert wait_outcome('query', {'type': 'canvas.status', 'waitSeconds': 30}, {'status': 'idle'})['satisfied'] is True
    for name, arguments, value in (('query', {'type': 'job.get'}, {'status': 'running'}),
                                   ('read_project', {}, {'project': {}}),
                                   ('query', {'type': 'job.status'}, {'error': 'missing'}),
                                   ('query', ['job.status'], {'jobs': []})):
        assert wait_outcome(name, arguments, value) is None


class _Gateway:
    closed = False

    def __init__(self, project_id, result):
        self.run = SimpleNamespace(project_id=project_id)
        self.result = result

    async def call(self, key, name, arguments):
        return self.result


def transported(result, arguments):
    directory = Path(tempfile.mkdtemp(prefix='od-'))
    socket = str(directory / 'cli.sock')

    async def scenario():
        queue = asyncio.Queue()
        project = uuid4()
        server, _ = await start_server(_Gateway(project, result), queue, socket, set())
        try:
            reader, writer = await asyncio.open_unix_connection(socket)
            writer.write((json.dumps({'id': '1', 'cliCommand': 'opendirector job wait', 'projectId': str(project),
                                      'name': 'query', 'arguments': arguments}) + '\n').encode())
            await writer.drain()
            response = json.loads(await reader.readline())
            writer.close()
            await writer.wait_closed()
            return response, await asyncio.wait_for(queue.get(), 5), await asyncio.wait_for(queue.get(), 5)
        finally:
            server.close()
            await server.wait_closed()
    try:
        return asyncio.run(scenario())
    finally:
        shutil.rmtree(directory, ignore_errors=True)


@requires_posix()
@pytest.mark.parametrize(
    ('arguments', 'value', 'expected_outcome'),
    [
        (
            {'type': 'job.status', 'waitSeconds': 60, 'until': 'all'},
            {'jobs': [{'id': 'a', 'status': 'running'}], 'terminal': False},
            {'kind': 'job.status', 'settled': False, 'satisfied': False, 'until': 'all', 'waitSeconds': 60, 'statuses': {'running': 1}},
        ),
        (
            {'type': 'job.status', 'waitSeconds': 60, 'until': 'any'},
            {'jobs': [{'id': 'a', 'status': 'succeeded'}, {'id': 'b', 'status': 'running'}], 'terminal': False},
            {'kind': 'job.status', 'settled': False, 'satisfied': True, 'until': 'any', 'waitSeconds': 60, 'statuses': {'succeeded': 1, 'running': 1}},
        ),
        (
            {'type': 'job.status', 'waitSeconds': 0},
            {'jobs': [{'id': 'a', 'status': 'running'}], 'terminal': False},
            {'kind': 'job.status', 'settled': False, 'satisfied': True, 'until': 'all', 'waitSeconds': 0, 'statuses': {'running': 1}},
        ),
    ],
    ids=['all-expired', 'any-satisfied', 'zero-duration'],
)
def test_transport_records_wait_outcome_for_all_expired_any_satisfied_and_zero_duration(arguments, value, expected_outcome):
    response, running, finished = transported(ToolResult(value=value), arguments)
    assert response['value'] == value
    assert 'waitOutcome' not in running
    assert finished['status'] == 'complete'
    assert finished['waitOutcome'] == expected_outcome


@requires_posix()
@pytest.mark.parametrize('arguments', [{'type': 'job.status'}, {'type': 'job.get', 'objectId': 'a'}])
def test_failed_calls_and_other_queries_carry_no_outcome(arguments):
    _, _, failed = transported(ToolResult(value={'error': 'gone'}, error='gone'), arguments)
    assert failed['status'] == 'failed' and 'waitOutcome' not in failed
    _, _, other = transported(ToolResult(value={'status': 'running'}), {'type': 'job.get', 'objectId': 'a'})
    assert 'waitOutcome' not in other

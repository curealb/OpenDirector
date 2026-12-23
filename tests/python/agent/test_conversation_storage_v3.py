from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import threading
import time
from uuid import UUID, uuid4, uuid5

from fastapi.testclient import TestClient
import pytest

from opendirector.agent import conversations as disk_store
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import local_projects
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api.agent import Conversations, Draft, MemoryRequest
from opendirector_api.localization import localized_error_for_language
from opendirector_api.main import create_app


pytestmark = pytest.mark.cpu


@pytest.fixture
def project_env(tmp_path):
    projects = CreationProjects(LocalProjects(tmp_path))
    pid, session = uuid4(), str(uuid4())
    receipt = projects.execute(parse_command({
        'type': 'project.create',
        'commandId': uuid4(),
        'projectId': pid,
        'payload': {'name': 'StorageV3'},
    }))
    assert receipt.status == 'applied'
    projects.open(pid, session)
    return projects, pid, session


def store_for(project_dir, pid, client_id=None):
    return disk_store.ConversationIndex(
        project_dir, pid, Draft().model_dump(mode='json', exclude={'clientId'}), client_id=client_id)


def user_message(text='hello'):
    return {'id': str(uuid4()), 'role': 'user', 'text': text}


def streaming_reply(user_id):
    return {'id': str(uuid5(UUID(user_id), 'assistant')), 'role': 'assistant', 'text': 'partial',
            'status': 'streaming', 'startedAt': '2026-01-01T00:00:00.000Z'}


@pytest.mark.parametrize('payload', [
    b'{broken',
    b'{"version":1,"messages":"not-a-list"}',
    b'{"version":1,"messages":[],"conversationId":"not-a-uuid"}',
    b'{"version":2,"messages":[]}',
])
def test_invalid_legacy_conversion_reports_explicit_error(tmp_path, payload):
    runs = tmp_path / 'agent-runs'
    runs.mkdir()
    old = runs / 'conversation.json'
    old.write_bytes(payload)
    with pytest.raises(ProjectError) as exc:
        disk_store.ConversationIndex(tmp_path, uuid4())
    assert exc.value.status == 409
    assert exc.value.code == 'conversation_migration_failed'
    assert old.read_bytes() == payload
    assert not (runs / 'conversations' / 'state.json').exists()


def test_v2_split_layout_migrates_once_to_v3(tmp_path):
    pid = uuid4()
    root = tmp_path / 'agent-runs' / 'conversations'
    root.mkdir(parents=True)
    first, second, alias = (str(uuid4()) for _ in range(3))
    user = user_message('migrated')
    first_value = {'conversationId': first, 'messages': [user], 'draft': 'saved draft',
                   'title': 'Custom', 'revision': 3, 'reusedCreateIds': [alias], 'queueSeq': 2}
    second_value = {'conversationId': second, 'messages': []}
    index_data = {'version': 2, 'activeId': first,
                  'items': {first: {'id': first, 'title': 'Custom', 'titleCustom': True,
                                    'messageCount': 1, 'hasDraft': True},
                            second: {'id': second, 'title': None, 'titleCustom': False,
                                     'messageCount': 0, 'hasDraft': False}},
                  'aliases': {alias: first}, 'turnId': {user['id']: first}, 'deletingIds': []}
    index_bytes = json.dumps(index_data).encode()
    first_bytes = json.dumps(first_value).encode()
    second_bytes = json.dumps(second_value).encode()
    (root / 'index.json').write_bytes(index_bytes)
    (root / f'{first}.json').write_bytes(first_bytes)
    (root / f'{second}.json').write_bytes(second_bytes)

    store = disk_store.ConversationIndex(tmp_path, pid)
    assert json.loads(store.state_file.read_text())['version'] == 3
    assert json.loads(store.summaries_file.read_text())['version'] == 3
    assert store.get(alias)['conversationId'] == first
    migrated = store.get(first)
    assert migrated['messages'] == [user]
    assert migrated['draft'] == 'saved draft'
    assert migrated['title'] == 'Custom' and migrated['revision'] == 3
    assert migrated['_queueSeq'] == 2
    assert store.listing()['activeId'] == first
    assert (root / 'drafts' / first / 'default.json').is_file()
    assert (root / 'index.json').read_bytes() == index_bytes
    assert (root / f'{first}.json').read_bytes() == first_bytes
    assert (root / f'{second}.json').read_bytes() == second_bytes

    (root / f'{first}.json').write_text(json.dumps({**first_value, 'messages': []}))
    reopened = disk_store.ConversationIndex(tmp_path, pid)
    assert reopened.get(first)['messages'] == [user]


def test_partial_tail_is_ignored_and_append_only_rejects_rewrites(tmp_path):
    pid = uuid4()
    store = disk_store.ConversationIndex(tmp_path, pid)
    cid = store.active
    first = user_message('one')
    store.save({'conversationId': cid, 'messages': [first]})
    stream = store._stream_path(cid)
    committed = stream.read_bytes()
    stream.write_bytes(stream.read_bytes() + b'{"v":1,"type":"patch","updates":[{"id":"half')

    reopened = disk_store.ConversationIndex(tmp_path, pid)
    assert reopened.get(cid)['messages'] == [first]
    second = user_message('two')
    value = reopened.get(cid)
    value['messages'].append(second)
    reopened.save(value)
    content = stream.read_bytes()
    assert content.startswith(committed)
    lines = [json.loads(line) for line in content.splitlines() if line]
    messages, _ = disk_store._fold_blocks(lines)
    assert messages == [first, second]
    before = stream.read_bytes()

    rewritten = reopened.get(cid)
    rewritten['messages'] = [first]
    with pytest.raises(ProjectError) as exc:
        reopened.save(rewritten)
    assert exc.value.code == 'conversation_append_only'
    assert stream.read_bytes() == before

    reordered = reopened.get(cid)
    reordered['messages'] = [second, first]
    with pytest.raises(ProjectError) as exc:
        reopened.save(reordered)
    assert exc.value.code == 'conversation_append_only'
    assert stream.read_bytes() == before

    prepended = reopened.get(cid)
    prepended['messages'] = [user_message('zero'), first, second]
    with pytest.raises(ProjectError) as exc:
        reopened.save(prepended)
    assert exc.value.code == 'conversation_append_only'
    assert stream.read_bytes() == before


def test_missing_stream_reports_corrupt(tmp_path):
    pid = uuid4()
    store = disk_store.ConversationIndex(tmp_path, pid)
    cid = store.active
    store.save({'conversationId': cid, 'messages': [user_message('lost')]})
    store._stream_path(cid).unlink()
    with pytest.raises(ProjectError) as exc:
        disk_store.ConversationIndex(tmp_path, pid)
    assert exc.value.code == 'conversation_storage_corrupt'


def test_missing_state_reports_corrupt_for_initialized_v3(tmp_path):
    pid = uuid4()
    store = disk_store.ConversationIndex(tmp_path, pid)
    cid = store.active
    message = user_message('kept')
    store.save({'conversationId': cid, 'messages': [message]})
    summaries_before = store.summaries_file.read_bytes()
    store.state_file.unlink()
    with pytest.raises(ProjectError) as exc:
        disk_store.ConversationIndex(tmp_path, pid)
    assert exc.value.code == 'conversation_storage_corrupt'
    assert store.summaries_file.read_bytes() == summaries_before


def test_malformed_v3_active_id_reports_corrupt(tmp_path):
    pid = uuid4()
    store = disk_store.ConversationIndex(tmp_path, pid)
    cid = store.active
    store.save({'conversationId': cid, 'messages': [user_message('kept')]})
    state = json.loads(store.state_file.read_text())
    state['activeId'] = str(uuid4())
    store.state_file.write_text(json.dumps(state))
    with pytest.raises(ProjectError) as exc:
        disk_store.ConversationIndex(tmp_path, pid)
    assert exc.value.code == 'conversation_storage_corrupt'


def test_missing_state_after_legacy_conversion_reports_corrupt(tmp_path):
    pid = uuid4()
    root = tmp_path / 'agent-runs'
    root.mkdir()
    legacy = root / 'conversation.json'
    legacy.write_text(json.dumps({'version': 1, 'conversationId': str(pid),
                                  'messages': [user_message('legacy')]}))
    store = disk_store.ConversationIndex(tmp_path, pid)
    store.state_file.unlink()
    with pytest.raises(ProjectError) as exc:
        disk_store.ConversationIndex(tmp_path, pid)
    assert exc.value.code == 'conversation_storage_corrupt'


@pytest.mark.parametrize('active', [
    None, [], {}, 7, True, '', 'not-a-uuid', '11111111-1111-1111-1111-111111111111',
])
def test_malformed_v2_active_id_reports_migration_failed(tmp_path, active):
    pid = uuid4()
    root = tmp_path / 'agent-runs' / 'conversations'
    root.mkdir(parents=True)
    index_file = root / 'index.json'
    payload = json.dumps({'version': 2, 'activeId': active, 'items': {}}).encode()
    index_file.write_bytes(payload)
    with pytest.raises(ProjectError) as exc:
        disk_store.ConversationIndex(tmp_path, pid)
    assert exc.value.code == 'conversation_migration_failed'
    assert index_file.read_bytes() == payload
    assert not (root / 'state.json').exists()


def test_missing_v2_active_id_reports_migration_failed(tmp_path):
    pid = uuid4()
    root = tmp_path / 'agent-runs' / 'conversations'
    root.mkdir(parents=True)
    index_file = root / 'index.json'
    payload = json.dumps({'version': 2, 'items': {}}).encode()
    index_file.write_bytes(payload)
    with pytest.raises(ProjectError) as exc:
        disk_store.ConversationIndex(tmp_path, pid)
    assert exc.value.code == 'conversation_migration_failed'
    assert index_file.read_bytes() == payload
    assert not (root / 'state.json').exists()


@pytest.mark.parametrize('key', ['queueSeq', '_queueSeq'])
def test_v2_queue_seq_key_is_migrated(tmp_path, key):
    pid = uuid4()
    root = tmp_path / 'agent-runs' / 'conversations'
    root.mkdir(parents=True)
    cid = str(uuid4())
    (root / 'index.json').write_text(json.dumps({
        'version': 2, 'activeId': cid, 'items': {cid: {'id': cid}},
        'aliases': {}, 'turnId': {}, 'deletingIds': [],
    }))
    (root / f'{cid}.json').write_text(json.dumps({
        'conversationId': cid, 'messages': [], key: 5,
    }))
    store = disk_store.ConversationIndex(tmp_path, pid)
    assert store.get(cid)['_queueSeq'] == 5
    assert json.loads(store.state_file.read_text())['queues'][cid] == 5


def test_legacy_draft_is_visible_through_client_partition_header(tmp_path):
    session = str(uuid4())
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
            'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}) as client:
        pid = str(uuid4())
        root = f'/api/creation/projects/{pid}'
        created = client.post(root + '/commands', json={
            'type': 'project.create', 'projectId': pid, 'commandId': str(uuid4()),
            'payload': {'name': 'LegacyDraft'}})
        assert created.status_code == 200, created.text
        assert client.post(root + '/open').status_code == 200
        cid = str(uuid4())
        legacy = tmp_path / 'projects' / pid / 'agent-runs' / 'conversation.json'
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy_payload = json.dumps({
            'version': 1, 'conversationId': cid, 'messages': [user_message('old')],
            'draft': 'legacy draft',
        }).encode()
        legacy.write_bytes(legacy_payload)
        path = root + '/assistant'
        header_a = {'X-OpenDirector-Client-Partition': 'client-a'}
        header_b = {'X-OpenDirector-Client-Partition': 'client-b'}
        assert client.get(path, headers=header_a).json()['draft'] == 'legacy draft'
        assert client.get(path + '/conversations', headers=header_a).json()['items'][0]['hasDraft']
        assert client.put(path + '/draft', headers=header_a,
                          json={'draft': 'legacy draft'}).status_code == 200
        drafts = tmp_path / 'projects' / pid / 'agent-runs' / 'conversations' / 'drafts' / cid
        assert json.loads((drafts / 'client-a.json').read_text())['draft'] == 'legacy draft'
        assert client.put(path + '/draft', json={'draft': 'default changed'}).status_code == 200
        assert client.get(path).json()['draft'] == 'default changed'
        assert client.get(path, headers=header_a).json()['draft'] == 'legacy draft'
        assert client.get(path, headers=header_b).json()['draft'] == 'default changed'
        assert client.put(path + '/draft', headers=header_a,
                          json={'draft': 'client draft'}).status_code == 200
        assert client.get(path, headers=header_a).json()['draft'] == 'client draft'
        assert client.get(path).json()['draft'] == 'default changed'
        assert legacy.read_bytes() == legacy_payload


def test_failed_migration_cleans_partial_files_and_retries(tmp_path, monkeypatch):
    pid = uuid4()
    root = tmp_path / 'agent-runs' / 'conversations'
    root.mkdir(parents=True)
    cid = str(uuid4())
    index_bytes = json.dumps({
        'version': 2, 'activeId': cid, 'items': {cid: {'id': cid}},
        'aliases': {}, 'turnId': {}, 'deletingIds': [],
    }).encode()
    value = {'conversationId': cid, 'messages': [user_message('migrate me')],
             'draft': 'kept draft'}
    value_bytes = json.dumps(value).encode()
    (root / 'index.json').write_bytes(index_bytes)
    (root / f'{cid}.json').write_bytes(value_bytes)
    real_staged = disk_store.staged_json

    def fail_summary(path, payload):
        if str(path).endswith('summaries.json'):
            raise OSError('disk full')
        return real_staged(path, payload)

    monkeypatch.setattr(disk_store, 'staged_json', fail_summary)
    with pytest.raises(ProjectError) as exc:
        disk_store.ConversationIndex(tmp_path, pid)
    assert exc.value.code == 'conversation_migration_failed'
    assert (root / 'index.json').read_bytes() == index_bytes
    assert (root / f'{cid}.json').read_bytes() == value_bytes
    assert not (root / 'state.json').exists()
    assert not (root / 'summaries.json').exists()
    assert not (root / 'migration.json').exists()
    assert not (root / 'streams').exists()
    assert not (root / 'drafts').exists()

    monkeypatch.setattr(disk_store, 'staged_json', real_staged)
    store = disk_store.ConversationIndex(tmp_path, pid)
    assert store.get(cid)['messages'] == value['messages']
    assert store.get(cid)['draft'] == 'kept draft'
    assert (root / 'state.json').is_file()
    assert not (root / 'migration.json').exists()


def test_interrupted_migration_marker_retries_from_legacy_source(tmp_path):
    pid = uuid4()
    runs = tmp_path / 'agent-runs'
    runs.mkdir()
    cid = str(uuid4())
    message = user_message('recover me')
    legacy = runs / 'conversation.json'
    payload = json.dumps({
        'version': 1, 'conversationId': cid, 'messages': [message],
    }).encode()
    legacy.write_bytes(payload)
    root = runs / 'conversations'
    (root / 'streams').mkdir(parents=True)
    (root / 'streams' / f'{cid}.jsonl').write_text('{"partial": true}\n')
    (root / '.opendirector-summaries.tmp').write_text('partial')
    (root / 'migration.json').write_text('{"version": 1}')
    store = disk_store.ConversationIndex(tmp_path, pid)
    assert store.get(cid)['messages'] == [message]
    assert legacy.read_bytes() == payload
    assert not (root / 'migration.json').exists()
    assert not (root / '.opendirector-summaries.tmp').exists()
    assert json.loads(store.state_file.read_text())['version'] == 3


@pytest.mark.parametrize('code', [
    'conversation_corrupt',
    'conversation_append_only',
    'conversation_storage_corrupt',
    'conversation_migration_failed',
])
def test_conversation_error_codes_are_localized_in_english(code):
    message = localized_error_for_language('en-US', chinese='对话错误。', status=409, code=code)
    assert message and message != '对话错误。'


def test_summary_blocks_append_without_modifying_messages(tmp_path):
    pid = uuid4()
    store = disk_store.ConversationIndex(tmp_path, pid)
    cid = store.active
    message = user_message('keep me')
    store.save({'conversationId': cid, 'messages': [message]})
    stream = store._stream_path(cid)
    before = stream.read_bytes()
    summary = {'text': 'checkpoint', 'messageCount': 1}
    store.append_summary(cid, summary)
    after = stream.read_bytes()
    assert after.startswith(before)
    assert json.loads(after[len(before):].decode()) == {'v': 1, 'type': 'summary', 'summary': summary}
    assert store.summary_blocks(cid) == [summary]
    assert store.get(cid)['messages'] == [message]
    reopened = disk_store.ConversationIndex(tmp_path, pid)
    assert reopened.get(cid)['messages'] == [message]
    assert reopened.summary_blocks(cid) == [summary]


def test_concurrent_queue_appends_keep_each_message_and_sequence(project_env):
    projects, pid, session = project_env
    first, second = Conversations(projects), Conversations(projects)
    left, right = user_message('left'), user_message('right')
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(first.queue, pid, session, left),
                   pool.submit(second.queue, pid, session, right)]
        results = [future.result(timeout=10) for future in futures]
    assert {item['queueSeq'] for item in results} == {1, 2}
    ordered = sorted(results, key=lambda item: item['queueSeq'])
    directory = projects._published_manifest(pid)[0]
    store = store_for(directory, pid)
    cid = store.active
    messages = store.get(cid)['messages']
    assert [item['id'] for item in messages] == [item['id'] for item in ordered]
    lines = store._stream_path(cid).read_bytes().splitlines()
    assert all(json.loads(line) for line in lines)
    assert len(lines) == 2


def test_restart_settles_chainless_streaming_once(project_env):
    projects, pid, _ = project_env
    directory = projects._published_manifest(pid)[0]
    store = store_for(directory, pid)
    cid = store.active
    user = user_message('long running')
    reply = streaming_reply(user['id'])
    store.save({**store.get(cid), 'messages': [user, reply]})
    stream_bytes = store._stream_path(cid).read_bytes()

    conversations = Conversations(projects)
    settled = conversations.update(pid)
    assistant = settled['messages'][-1]
    assert assistant['status'] == 'interrupted'
    assert assistant['startedAt'] == reply['startedAt']
    assert 'finishedAt' not in assistant and 'durationMs' not in assistant
    on_disk = store_for(directory, pid)
    assert on_disk.get(cid)['messages'][-1]['status'] == 'interrupted'
    assert json.loads(on_disk.state_file.read_text())['activeTurn'] is None
    assert on_disk._stream_path(cid).read_bytes().startswith(stream_bytes)

    state_bytes = on_disk.state_file.read_bytes()
    summary_bytes = on_disk.summaries_file.read_bytes()
    settled_bytes = on_disk._stream_path(cid).read_bytes()
    assert conversations.update(pid)['messages'][-1]['status'] == 'interrupted'
    conversations.list(pid)
    assert on_disk.state_file.read_bytes() == state_bytes
    assert on_disk.summaries_file.read_bytes() == summary_bytes
    assert on_disk._stream_path(cid).read_bytes() == settled_bytes


def test_read_settlement_does_not_materialize_non_default_draft(tmp_path):
    session = str(uuid4())
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
            'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}) as client:
        pid = str(uuid4())
        root = f'/api/creation/projects/{pid}'
        created = client.post(root + '/commands', json={
            'type': 'project.create', 'projectId': pid, 'commandId': str(uuid4()),
            'payload': {'name': 'SettleDraft'}})
        assert created.status_code == 200, created.text
        assert client.post(root + '/open').status_code == 200
        path = root + '/assistant'
        cid = client.get(path).json()['conversationId']
        assert client.put(path + '/draft', json={'draft': 'shared draft'}).status_code == 200

        project_dir = tmp_path / 'projects' / pid
        store = store_for(project_dir, UUID(pid))
        user = user_message('long running')
        reply = streaming_reply(user['id'])
        store.save({**store.get(cid), 'messages': [user, reply], 'draft': 'shared draft'})
        drafts = project_dir / 'agent-runs' / 'conversations' / 'drafts' / cid
        assert sorted(item.name for item in drafts.iterdir()) == ['default.json']

        header_b = {'X-OpenDirector-Client-Partition': 'client-b'}
        listing = client.get(path + '/conversations', headers=header_b).json()['items']
        assert listing[0]['hasDraft'] is True
        fetched = client.get(path, headers=header_b).json()
        assert fetched['messages'][-1]['status'] == 'interrupted'
        assert fetched['draft'] == 'shared draft'
        assert sorted(item.name for item in drafts.iterdir()) == ['default.json']

        assert client.put(path + '/draft', json={'draft': 'updated shared'}).status_code == 200
        assert client.get(path, headers=header_b).json()['draft'] == 'updated shared'
        assert sorted(item.name for item in drafts.iterdir()) == ['default.json']


def test_delete_syncs_archive_target_before_journal_removal(tmp_path, monkeypatch):
    pid = uuid4()
    store = disk_store.ConversationIndex(tmp_path, pid)
    first = store.active
    store.save({**store.get(first), 'messages': [user_message('stay')], 'draft': 'first'})
    second = str(uuid4())
    other = store_for(tmp_path, pid, client_id='client-a')
    other.save({'conversationId': second, 'messages': [user_message('go')],
                'draft': 'second'}, activate=True)
    store = disk_store.ConversationIndex(tmp_path, pid)
    target_dir = store.archive_dir / second
    synced = []
    real_sync = disk_store.sync_directory

    def track(path):
        synced.append((path, store.journal_file.exists()))
        real_sync(path)

    monkeypatch.setattr(disk_store, 'sync_directory', track)
    store.save(remove=second)
    assert not store.journal_file.exists()
    assert (target_dir, True) in synced
    assert (store.archive_dir / second / 'stream.jsonl').is_file()
    assert (store.archive_dir / second / 'drafts' / 'client-a.json').is_file()


def test_delete_archives_stream_and_drafts_without_touching_other_stream(project_env):
    projects, pid, session = project_env
    directory = projects._published_manifest(pid)[0]
    store = store_for(directory, pid)
    first = store.active
    first_message = user_message('stay')
    store.save({**store.get(first), 'messages': [first_message]})
    second = str(uuid4())
    second_store = store_for(directory, pid, client_id='client-a')
    second_value = {'conversationId': second, 'messages': [user_message('go')], 'draft': 'archived draft'}
    second_store.save(second_value, activate=True)
    first_stream = store._stream_path(first)
    first_bytes = first_stream.read_bytes()
    second_stream = store._stream_path(second)
    second_bytes = second_stream.read_bytes()

    result = Conversations(projects).delete(pid, UUID(second), session)
    assert result['activeId'] == first
    assert second not in {item['id'] for item in result['items']}
    assert first_stream.read_bytes() == first_bytes
    assert not second_stream.exists()
    archived_stream = store.archive_dir / second / 'stream.jsonl'
    assert archived_stream.read_bytes() == second_bytes
    assert (store.archive_dir / second / 'drafts' / 'client-a.json').is_file()
    assert second in json.loads(store.state_file.read_text())['deletingIds']


def test_draft_clients_are_isolated_via_header_and_body(tmp_path):
    session = str(uuid4())
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
            'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}) as client:
        pid = str(uuid4())
        root = f'/api/creation/projects/{pid}'
        created = client.post(root + '/commands', json={
            'type': 'project.create', 'projectId': pid, 'commandId': str(uuid4()),
            'payload': {'name': 'DraftClients'}})
        assert created.status_code == 200, created.text
        assert client.post(root + '/open').status_code == 200
        path = root + '/assistant'
        cid = client.get(path).json()['conversationId']
        header_a = {'X-OpenDirector-Client-Partition': 'client-a'}
        header_b = {'X-OpenDirector-Client-Partition': 'client-b'}
        assert client.put(path + '/draft', headers=header_a,
                          json={'draft': 'A', 'clientId': 'client-a', 'automaticImageSelection': False}).status_code == 200
        saved_a = client.get(path, headers=header_a).json()
        assert saved_a['draft'] == 'A'
        assert saved_a['automaticImageSelection'] is False
        saved_b = client.get(path, headers=header_b).json()
        assert saved_b['draft'] == ''
        assert saved_b['automaticImageSelection'] is True
        assert client.get(path).json()['draft'] == ''

        conversations_root = tmp_path / 'projects' / pid / 'agent-runs' / 'conversations'
        stable = {path.relative_to(conversations_root): path.read_bytes()
                  for path in conversations_root.rglob('*.json*')
                  if path.parent.parent.name != 'drafts' and path.name != 'state.json'
                  and path.name != 'summaries.json'}
        state_before = (conversations_root / 'state.json').read_bytes()
        summaries_before = (conversations_root / 'summaries.json').read_bytes()

        assert client.put(path + '/draft', headers=header_b, json={'draft': 'B'}).status_code == 200
        assert client.get(path, headers=header_a).json()['draft'] == 'A'
        assert client.get(path, headers=header_b).json()['draft'] == 'B'
        assert client.put(path + '/draft', headers=header_a, json={'draft': 'A2'}).status_code == 200
        assert client.get(path, headers=header_b).json()['draft'] == 'B'
        assert client.get(path, headers=header_a).json()['draft'] == 'A2'

        listing_a = client.get(path + '/conversations', headers=header_a).json()['items']
        listing_b = client.get(path + '/conversations', headers=header_b).json()['items']
        listing_default = client.get(path + '/conversations').json()['items']
        assert listing_a[0]['hasDraft'] and listing_b[0]['hasDraft']
        assert not listing_default[0]['hasDraft']
        drafts = conversations_root / 'drafts' / cid
        assert json.loads((drafts / 'client-a.json').read_text())['draft'] == 'A2'
        assert json.loads((drafts / 'client-b.json').read_text())['draft'] == 'B'
        assert not (drafts / 'default.json').exists()
        assert (conversations_root / 'state.json').read_bytes() == state_before
        assert (conversations_root / 'summaries.json').read_bytes() == summaries_before
        for relative, content in stable.items():
            assert (conversations_root / relative).read_bytes() == content


def test_draft_publish_lock_isolated_per_project_and_not_held_during_staging(project_env, monkeypatch):
    projects, pid, session = project_env
    other_pid, other_session = uuid4(), str(uuid4())
    projects.execute(parse_command({
        'type': 'project.create', 'commandId': uuid4(), 'projectId': other_pid,
        'payload': {'name': 'OtherProject'}}))
    projects.open(other_pid, other_session)
    conversations = Conversations(projects)

    staged, resume_stage = threading.Event(), threading.Event()
    real_staged = disk_store.staged_json

    def pause_stage(path, value):
        if path.parent.parent.name == 'drafts' and str(pid) in path.parts:
            staged.set()
            assert resume_stage.wait(10)
        return real_staged(path, value)

    monkeypatch.setattr(disk_store, 'staged_json', pause_stage)
    with ThreadPoolExecutor(max_workers=2) as pool:
        draft_future = pool.submit(conversations.update, pid, session, draft=Draft(draft='A'))
        try:
            assert staged.wait(5)
            lock_free = pool.submit(lambda: _acquire_project_lock(projects.local, pid))
            assert lock_free.result(timeout=2) is True
            other = conversations.update(other_pid, other_session, draft=Draft(draft='B'))
            assert other['draft'] == 'B'
        finally:
            resume_stage.set()
        assert draft_future.result(timeout=5)['draft'] == 'A'

    publishing, resume_publish = threading.Event(), threading.Event()
    real_replace = local_projects._replace_json

    def pause_publish(temporary, path):
        if path.parent.parent.name == 'drafts' and str(pid) in path.parts:
            publishing.set()
            assert resume_publish.wait(10)
        real_replace(temporary, path)

    monkeypatch.setattr(disk_store, 'staged_json', real_staged)
    monkeypatch.setattr(local_projects, '_replace_json', pause_publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        update_future = pool.submit(conversations.update, pid, session, draft=Draft(draft='A2'))
        try:
            assert publishing.wait(5)
            other = conversations.update(other_pid, other_session, draft=Draft(draft='B2'))
            assert other['draft'] == 'B2'
        finally:
            resume_publish.set()
        assert update_future.result(timeout=5)['draft'] == 'A2'
    assert conversations.update(pid)['draft'] == 'A2'
    assert conversations.update(other_pid)['draft'] == 'B2'

def test_draft_lock_hold_is_shorter_than_project_commit(project_env, monkeypatch):
    projects, pid, session = project_env
    conversations = Conversations(projects)
    conversations.update(pid, session, draft=Draft(draft='seed'))
    holds = {'draft': [], 'commit': []}
    real_project_lock = projects.local.project_write_lock
    real_publication_lock = projects._publication_lock

    class TrackedLock:
        def __init__(self, inner, bucket):
            self.inner = inner
            self.bucket = bucket
            self.started = None

        def __enter__(self):
            self.inner.acquire()
            self.started = time.perf_counter()
            return self

        def __exit__(self, *args):
            holds[self.bucket].append(time.perf_counter() - self.started)
            self.inner.release()

        def acquire(self, *args, **kwargs):
            return self.inner.acquire(*args, **kwargs)

        def release(self):
            return self.inner.release()

    monkeypatch.setattr(projects.local, 'project_write_lock',
                        lambda project_id: TrackedLock(real_project_lock(project_id), 'draft'))
    monkeypatch.setattr(projects, '_publication_lock',
                        lambda project_id: TrackedLock(real_publication_lock(project_id), 'commit'))
    for index in range(7):
        conversations.update(pid, session, draft=Draft(draft=f'draft-{index}'))
        projects.execute(parse_command({
            'type': 'canvas.show', 'projectId': pid, 'commandId': uuid4(),
            'payload': {'item': {'id': str(uuid4()), 'projectId': str(pid), 'kind': 'text',
                                 'title': f'Node {index}', 'binding': {'role': 'empty'}}},
        }), session=session)
    assert len(holds['draft']) == 7 and len(holds['commit']) == 7
    assert statistics.median(holds['draft']) < statistics.median(holds['commit'])


def test_failed_publication_restores_metadata_and_allows_retry(project_env, monkeypatch):
    projects, pid, session = project_env
    conversations = Conversations(projects)
    conversations.update(pid, session, draft=Draft(draft='seed'))
    directory = projects._published_manifest(pid)[0]
    store = store_for(directory, pid)
    cid = store.active
    stream = store._stream_path(cid)
    summaries_before = store.summaries_file.read_bytes()
    state_before = store.state_file.read_bytes()
    stream_before = stream.read_bytes()
    turn_id = str(uuid4())
    real_replace = local_projects._replace_json

    def fail_state(temporary, path):
        if path == store.state_file:
            raise OSError('state publish failed')
        real_replace(temporary, path)

    monkeypatch.setattr(local_projects, '_replace_json', fail_state)
    with pytest.raises(OSError, match='state publish failed'):
        conversations.update(pid, session, begin={'id': turn_id, 'role': 'user', 'text': 'retry me'})
    assert store.summaries_file.read_bytes() == summaries_before
    assert store.state_file.read_bytes() == state_before
    assert stream.read_bytes() == stream_before
    monkeypatch.setattr(local_projects, '_replace_json', real_replace)
    accepted = conversations.update(pid, session, begin={'id': turn_id, 'role': 'user', 'text': 'retry me'})
    assert accepted['messages'][0]['id'] == turn_id


def test_failed_delete_restores_archive_and_metadata_and_allows_retry(project_env, monkeypatch):
    projects, pid, session = project_env
    directory = projects._published_manifest(pid)[0]
    store = store_for(directory, pid)
    first = store.active
    store.save({**store.get(first), 'messages': [user_message('stay')]})
    second = str(uuid4())
    second_store = store_for(directory, pid, client_id='client-a')
    second_store.save({'conversationId': second, 'messages': [user_message('remove')], 'draft': 'keep'},
                      activate=True)
    conversations = Conversations(projects)
    first_stream = store._stream_path(first)
    second_stream = store._stream_path(second)
    first_before = first_stream.read_bytes()
    second_before = second_stream.read_bytes()
    summaries_before = store.summaries_file.read_bytes()
    state_before = store.state_file.read_bytes()
    real_replace = local_projects._replace_json

    def fail_state(temporary, path):
        if path == store.state_file:
            raise OSError('state publish failed')
        real_replace(temporary, path)

    monkeypatch.setattr(local_projects, '_replace_json', fail_state)
    with pytest.raises(OSError, match='state publish failed'):
        conversations.delete(pid, UUID(second), session)
    assert store.summaries_file.read_bytes() == summaries_before
    assert store.state_file.read_bytes() == state_before
    assert first_stream.read_bytes() == first_before
    assert second_stream.read_bytes() == second_before
    assert (store._draft_dir(second) / 'client-a.json').is_file()
    reopened = Conversations(projects)
    assert second in {item['id'] for item in reopened.list(pid)['items']}
    monkeypatch.setattr(local_projects, '_replace_json', real_replace)
    result = conversations.delete(pid, UUID(second), session)
    assert second not in {item['id'] for item in result['items']}
    assert not second_stream.exists()
    assert (store.archive_dir / second / 'stream.jsonl').read_bytes() == second_before


def _acquire_project_lock(local, pid):
    lock = local.project_write_lock(pid)
    try:
        acquired = lock.acquire(timeout=0.5)
    except Exception:
        return False
    if acquired:
        lock.release()
    return bool(acquired)


def _run_crash_save(root, pid, action, kill_path_name, kill_after=False):
    source = Path(__file__).resolve().parents[3]
    env = dict(os.environ)
    existing = env.get('PYTHONPATH')
    paths = [str(source / 'packages/core/src'), str(source / 'apps/api/src')]
    if existing:
        paths.append(existing)
    env['PYTHONPATH'] = os.pathsep.join(paths)
    code = f"""
import os
from pathlib import Path
from opendirector.agent.conversations import ConversationIndex
from opendirector.infrastructure import local_projects
from opendirector_api.agent import Draft

root = Path({str(root)!r})
pid = {str(pid)!r}
defaults = Draft().model_dump(mode='json', exclude={{'clientId'}})
store = ConversationIndex(root, pid, defaults)
real_replace = local_projects._replace_json

def replace(temporary, path):
    if path == store.root / {kill_path_name!r}:
        if {kill_after!r}:
            real_replace(temporary, path)
        os._exit(99)
    return real_replace(temporary, path)

local_projects._replace_json = replace
{action}
"""
    result = subprocess.run([sys.executable, '-c', code], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 99, result.stderr


@pytest.mark.parametrize('kill_after', [False, True])
def test_crash_during_first_save_recovers_clean_store(tmp_path, kill_after):
    pid = uuid4()
    defaults = Draft().model_dump(mode='json', exclude={'clientId'})
    message = user_message('crash first save')
    action = (
        "import json\n"
        "value = store.get()\n"
        "value['draft'] = 'first draft'\n"
        "value['messages'] = [json.loads(" + repr(json.dumps(message)) + ")]\n"
        "store.save(value)\n"
    )
    _run_crash_save(tmp_path, pid, action, 'state.json', kill_after)
    root = tmp_path / 'agent-runs' / 'conversations'
    assert (root / 'publication.json').is_file()
    recovered = disk_store.ConversationIndex(tmp_path, pid, defaults)
    assert not (root / 'publication.json').exists()
    assert not (root / 'state.json').exists()
    assert not (root / 'summaries.json').exists()
    cid = recovered.active
    value = recovered.get(cid)
    assert value['messages'] == []
    assert value['draft'] == ''
    assert not recovered._stream_path(cid).exists()
    recovered.save({**value, 'draft': 'after recovery', 'messages': [message]})
    reopened = disk_store.ConversationIndex(tmp_path, pid, defaults)
    assert reopened.get(cid)['messages'] == [message]
    assert reopened.get(cid)['draft'] == 'after recovery'


def test_crash_during_append_rolls_back_stream_and_summaries(tmp_path):
    pid = uuid4()
    defaults = Draft().model_dump(mode='json', exclude={'clientId'})
    store = disk_store.ConversationIndex(tmp_path, pid, defaults)
    cid = store.active
    first = user_message('first')
    store.save({**store.get(cid), 'messages': [first]})
    stream = store._stream_path(cid)
    stream_before = stream.read_bytes()
    summaries_before = store.summaries_file.read_bytes()
    state_before = store.state_file.read_bytes()
    second = user_message('second')
    action = (
        "import json\n"
        "value = store.get()\n"
        "value['messages'].append(json.loads(" + repr(json.dumps(second)) + "))\n"
        "store.save(value)\n"
    )
    _run_crash_save(tmp_path, pid, action, 'summaries.json', kill_after=True)
    assert store.journal_file.is_file()
    reopened = disk_store.ConversationIndex(tmp_path, pid, defaults)
    assert not store.journal_file.exists()
    assert reopened.get(cid)['messages'] == [first]
    assert stream.read_bytes() == stream_before
    assert store.summaries_file.read_bytes() == summaries_before
    assert store.state_file.read_bytes() == state_before
    reopened.save({**reopened.get(cid), 'messages': [first, second]})
    final = disk_store.ConversationIndex(tmp_path, pid, defaults)
    assert final.get(cid)['messages'] == [first, second]


@pytest.mark.parametrize(('kill_name', 'kill_after'), [
    ('summaries.json', False),
    ('state.json', False),
    ('state.json', True),
])
def test_crash_during_delete_restores_archived_conversation(tmp_path, kill_name, kill_after):
    pid = uuid4()
    defaults = Draft().model_dump(mode='json', exclude={'clientId'})
    store = disk_store.ConversationIndex(tmp_path, pid, defaults)
    first = store.active
    store.save({**store.get(first), 'messages': [user_message('stay')]})
    second = str(uuid4())
    second_store = disk_store.ConversationIndex(tmp_path, pid, defaults, client_id='client-a')
    second_store.save({'conversationId': second, 'messages': [user_message('remove')],
                       'draft': 'keep'}, activate=True)
    second_stream = store._stream_path(second)
    second_draft = store._draft_path(second, 'client-a')
    stream_before = second_stream.read_bytes()
    draft_before = second_draft.read_bytes()
    summaries_before = store.summaries_file.read_bytes()
    state_before = store.state_file.read_bytes()
    action = f"store.save(remove={second!r})\n"
    _run_crash_save(tmp_path, pid, action, kill_name, kill_after)
    assert store.journal_file.is_file()
    assert store._archive_dir(second).exists()
    assert not second_stream.exists()
    reopened = disk_store.ConversationIndex(tmp_path, pid, defaults, client_id='client-a')
    assert not store.journal_file.exists()
    assert not store._archive_dir(second).exists()
    assert reopened.active == second
    assert second in {item['id'] for item in reopened.listing()['items']}
    assert reopened.get(second)['messages'][0]['text'] == 'remove'
    assert reopened.get(second)['draft'] == 'keep'
    assert second_stream.read_bytes() == stream_before
    assert second_draft.read_bytes() == draft_before
    assert store.summaries_file.read_bytes() == summaries_before
    assert store.state_file.read_bytes() == state_before
    reopened.save(remove=second)
    assert not second_stream.exists()
    assert (store.archive_dir / second / 'stream.jsonl').read_bytes() == stream_before
    assert (store.archive_dir / second / 'drafts' / 'client-a.json').read_bytes() == draft_before
    final = disk_store.ConversationIndex(tmp_path, pid, defaults)
    assert second not in {item['id'] for item in final.listing()['items']}


def test_crash_during_delete_restores_preexisting_archive_target(tmp_path):
    pid = uuid4()
    defaults = Draft().model_dump(mode='json', exclude={'clientId'})
    store = disk_store.ConversationIndex(tmp_path, pid, defaults)
    first = store.active
    store.save({**store.get(first), 'messages': [user_message('stay')]})
    second = str(uuid4())
    second_store = disk_store.ConversationIndex(tmp_path, pid, defaults, client_id='client-a')
    second_store.save({'conversationId': second, 'messages': [user_message('remove')],
                       'draft': 'keep'}, activate=True)
    archive = store._archive_dir(second)
    archive.mkdir(parents=True)
    old_stream = archive / 'stream.jsonl'
    old_stream.write_bytes(b'old archive stream\n')
    old_drafts = archive / 'drafts'
    old_drafts.mkdir()
    old_draft = old_drafts / 'client-a.json'
    old_draft.write_bytes(b'old archive draft')
    second_stream = store._stream_path(second)
    second_draft = store._draft_path(second, 'client-a')
    stream_before = second_stream.read_bytes()
    draft_before = second_draft.read_bytes()
    action = f"store.save(remove={second!r})\n"
    _run_crash_save(tmp_path, pid, action, 'state.json')
    assert store.journal_file.is_file()
    reopened = disk_store.ConversationIndex(tmp_path, pid, defaults, client_id='client-a')
    assert not store.journal_file.exists()
    assert second_stream.read_bytes() == stream_before
    assert second_draft.read_bytes() == draft_before
    assert old_stream.read_bytes() == b'old archive stream\n'
    assert old_draft.read_bytes() == b'old archive draft'
    assert reopened.get(second)['draft'] == 'keep'


@pytest.mark.parametrize('payload', [
    b'{broken',
    b'{"version":1,"snapshots":{"../state.json":null}}',
    b'{"version":1,"snapshots":{},"stream":{"path":"streams/x.jsonl","existed":"no","before":0}}',
])
def test_malformed_publication_journal_reports_corrupt(tmp_path, payload):
    pid = uuid4()
    defaults = Draft().model_dump(mode='json', exclude={'clientId'})
    store = disk_store.ConversationIndex(tmp_path, pid, defaults)
    cid = store.active
    store.save({**store.get(cid), 'messages': [user_message('keep')]})
    store.journal_file.write_bytes(payload)
    with pytest.raises(ProjectError) as error:
        disk_store.ConversationIndex(tmp_path, pid, defaults)
    assert error.value.code == 'conversation_storage_corrupt'


@pytest.mark.parametrize(('field', 'value'), [('draft', 7), ('assets', {}), ('runtimeModel', 7),
                                              ('skills', 'text'), ('modelSelections', [])])
def test_invalid_draft_field_types_report_corrupt(tmp_path, field, value):
    pid = uuid4()
    defaults = Draft().model_dump(mode='json', exclude={'clientId'})
    store = disk_store.ConversationIndex(tmp_path, pid, defaults)
    cid = store.active
    store.save({**store.get(cid), 'messages': [user_message('hello')], 'draft': 'saved'})
    path = store._draft_path(cid, store.client_id)
    data = json.loads(path.read_text(encoding='utf-8'))
    data[field] = value
    path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ProjectError) as error:
        disk_store.ConversationIndex(tmp_path, pid, defaults).listing()
    assert error.value.code == 'conversation_storage_corrupt'


def test_invalid_draft_input_reports_corrupt_without_writing(tmp_path):
    pid = uuid4()
    defaults = Draft().model_dump(mode='json', exclude={'clientId'})
    store = disk_store.ConversationIndex(tmp_path, pid, defaults)
    cid = store.active
    with pytest.raises(ProjectError) as error:
        store.save({**store.get(cid), 'draft': 7, 'messages': [user_message('invalid')]})
    assert error.value.code == 'conversation_corrupt'
    assert not store._stream_path(cid).exists()
    assert not store.journal_file.exists()


def test_invalid_legacy_draft_field_types_report_migration_failed(tmp_path):
    runs = tmp_path / 'agent-runs'
    runs.mkdir(parents=True)
    legacy = runs / 'conversation.json'
    legacy.write_text(json.dumps({'version': 1, 'conversationId': str(uuid4()),
                                  'messages': [], 'draft': 7}), encoding='utf-8')
    before = legacy.read_bytes()
    defaults = Draft().model_dump(mode='json', exclude={'clientId'})
    with pytest.raises(ProjectError) as error:
        disk_store.ConversationIndex(tmp_path, uuid4(), defaults)
    assert error.value.code == 'conversation_migration_failed'
    assert legacy.read_bytes() == before


def test_crash_before_delete_archive_apply_keeps_preexisting_target(tmp_path):
    pid = uuid4()
    defaults = Draft().model_dump(mode='json', exclude={'clientId'})
    store = disk_store.ConversationIndex(tmp_path, pid, defaults)
    first = store.active
    store.save({**store.get(first), 'messages': [user_message('stay')]})
    second = str(uuid4())
    second_store = disk_store.ConversationIndex(tmp_path, pid, defaults, client_id='client-a')
    second_store.save({'conversationId': second, 'messages': [user_message('remove')],
                       'draft': 'keep'}, activate=True)
    archive = store._archive_dir(second)
    archive.mkdir(parents=True)
    old_stream = archive / 'stream.jsonl'
    old_stream.write_bytes(b'old archive stream\n')
    old_drafts = archive / 'drafts'
    old_drafts.mkdir()
    old_draft = old_drafts / 'client-a.json'
    old_draft.write_bytes(b'old archive draft')
    second_stream = store._stream_path(second)
    second_draft = store._draft_path(second, 'client-a')
    stream_before = second_stream.read_bytes()
    draft_before = second_draft.read_bytes()
    action = f"store.save(remove={second!r})\n"
    _run_crash_save(tmp_path, pid, action, 'publication.json', kill_after=True)
    assert store.journal_file.is_file()
    assert second_stream.read_bytes() == stream_before
    assert second_draft.read_bytes() == draft_before
    assert old_stream.read_bytes() == b'old archive stream\n'
    assert old_draft.read_bytes() == b'old archive draft'
    reopened = disk_store.ConversationIndex(tmp_path, pid, defaults, client_id='client-a')
    assert not store.journal_file.exists()
    assert reopened.get(second)['messages'][0]['text'] == 'remove'
    assert reopened.get(second)['draft'] == 'keep'
    assert old_stream.read_bytes() == b'old archive stream\n'
    assert old_draft.read_bytes() == b'old archive draft'
    reopened.save(remove=second)
    assert not second_stream.exists()
    assert (archive / 'stream.jsonl').read_bytes() == stream_before
    assert (archive / 'drafts' / 'client-a.json').read_bytes() == draft_before
    final = disk_store.ConversationIndex(tmp_path, pid, defaults)
    assert second not in {item['id'] for item in final.listing()['items']}


def test_recovery_retry_is_idempotent_with_leftover_journal(tmp_path):
    pid = uuid4()
    defaults = Draft().model_dump(mode='json', exclude={'clientId'})
    store = disk_store.ConversationIndex(tmp_path, pid, defaults)
    first = store.active
    store.save({**store.get(first), 'messages': [user_message('stay')]})
    second = str(uuid4())
    second_store = disk_store.ConversationIndex(tmp_path, pid, defaults, client_id='client-a')
    second_store.save({'conversationId': second, 'messages': [user_message('remove')],
                       'draft': 'keep'}, activate=True)
    archive = store._archive_dir(second)
    archive.mkdir(parents=True)
    old_stream = archive / 'stream.jsonl'
    old_stream.write_bytes(b'old archive stream\n')
    action = f"store.save(remove={second!r})\n"
    _run_crash_save(tmp_path, pid, action, 'state.json')
    journal_bytes = store.journal_file.read_bytes()
    first_recovery = disk_store.ConversationIndex(tmp_path, pid, defaults, client_id='client-a')
    assert not store.journal_file.exists()
    assert first_recovery.get(second)['draft'] == 'keep'
    assert old_stream.read_bytes() == b'old archive stream\n'
    store.journal_file.write_bytes(journal_bytes)
    second_recovery = disk_store.ConversationIndex(tmp_path, pid, defaults, client_id='client-a')
    assert not store.journal_file.exists()
    assert second_recovery.get(second)['messages'][0]['text'] == 'remove'
    assert second_recovery.get(second)['draft'] == 'keep'
    assert old_stream.read_bytes() == b'old archive stream\n'


def test_directory_sync_error_propagates_and_rolls_back(tmp_path, monkeypatch):
    pid = uuid4()
    defaults = Draft().model_dump(mode='json', exclude={'clientId'})
    store = disk_store.ConversationIndex(tmp_path, pid, defaults)
    cid = store.active
    first = user_message('first')
    store.save({**store.get(cid), 'messages': [first]})
    stream = store._stream_path(cid)
    stream_before = stream.read_bytes()
    summaries_before = store.summaries_file.read_bytes()
    state_before = store.state_file.read_bytes()
    real_sync = disk_store.sync_directory
    failed = {'done': False}

    def fail_streams_sync(path):
        if not failed['done'] and path == store.streams_dir:
            failed['done'] = True
            assert store.journal_file.is_file()
            raise OSError('directory sync failed')
        real_sync(path)

    monkeypatch.setattr(disk_store, 'sync_directory', fail_streams_sync)
    with pytest.raises(OSError, match='directory sync failed'):
        store.save({**store.get(cid), 'messages': [first, user_message('second')]})
    assert failed['done']
    assert not store.journal_file.exists()
    assert stream.read_bytes() == stream_before
    assert store.summaries_file.read_bytes() == summaries_before
    assert store.state_file.read_bytes() == state_before
    monkeypatch.setattr(disk_store, 'sync_directory', real_sync)
    reopened = disk_store.ConversationIndex(tmp_path, pid, defaults)
    assert reopened.get(cid)['messages'] == [first]


def test_client_partition_keys_avoid_case_collisions_and_reserved_names(tmp_path):
    assert disk_store._client_key('client-a') == 'client-a'
    assert disk_store._client_key('default') == 'default'
    assert disk_store._client_key('Client-A') != disk_store._client_key('client-a')
    assert disk_store._client_key('Client-A') != 'Client-A'
    for value in ('CON', 'con', 'nul', 'COM1', 'lpt9', 'com1.txt', 'trailing.'):
        key = disk_store._client_key(value)
        assert key.startswith('h-') and len(key) == 34
    hashed = disk_store._client_key('Secret')
    assert disk_store._client_key(hashed) != hashed

    pid = uuid4()
    store = disk_store.ConversationIndex(tmp_path, pid)
    cid = store.active
    upper = disk_store.ConversationIndex(tmp_path, pid, client_id='Client-A')
    lower = disk_store.ConversationIndex(tmp_path, pid, client_id='client-a')
    upper.save({**upper.get(cid), 'draft': 'upper'})
    lower.save({**lower.get(cid), 'draft': 'lower'})
    reserved = disk_store.ConversationIndex(tmp_path, pid, client_id='CON')
    reserved.save({**reserved.get(cid), 'draft': 'reserved'})
    assert disk_store.ConversationIndex(tmp_path, pid, client_id='Client-A').get(cid)['draft'] == 'upper'
    assert disk_store.ConversationIndex(tmp_path, pid, client_id='client-a').get(cid)['draft'] == 'lower'
    assert disk_store.ConversationIndex(tmp_path, pid, client_id='CON').get(cid)['draft'] == 'reserved'
    assert disk_store.ConversationIndex(tmp_path, pid, client_id='con').get(cid)['draft'] == ''
    names = sorted(path.name for path in store._draft_dir(cid).iterdir())
    assert len(names) == 3 and len({name.casefold() for name in names}) == 3
    assert 'client-a.json' in names and 'Client-A.json' not in names


def test_store_load_and_settlement_checks_do_not_read_streams(tmp_path, monkeypatch):
    pid = uuid4()
    store = disk_store.ConversationIndex(tmp_path, pid)
    cid = store.active
    store.save({**store.get(cid), 'messages': [user_message('one')]})
    other = str(uuid4())
    streaming_store = disk_store.ConversationIndex(tmp_path, pid, client_id='client-a')
    user = user_message('two')
    streaming_store.save({'conversationId': other, 'messages': [user, streaming_reply(user['id'])]},
                         activate=True)
    reads = []
    real_read = disk_store.ConversationIndex._read_stream_file

    def track(self, path):
        reads.append(path.name)
        return real_read(self, path)

    monkeypatch.setattr(disk_store.ConversationIndex, '_read_stream_file', track)
    reopened = disk_store.ConversationIndex(tmp_path, pid)
    assert reads == []
    listing = reopened.listing()
    assert len(listing['items']) == 2
    assert reads == []
    assert reopened.needs_settle(cid) is False
    assert reopened.needs_settle(other) is True
    assert reads == []
    assert reopened.get(other)['messages'][0]['text'] == 'two'
    assert len(reads) == 1


def test_fold_blocks_patch_updates_and_inserts_through_id_map():
    base = [user_message(f'm{index}') for index in range(8)]
    inserted = {'id': str(uuid4()), 'role': 'assistant', 'text': 'inserted'}
    updated_tail = {'id': str(uuid4()), 'role': 'assistant', 'text': 'tail'}
    blocks = [
        {'v': 1, 'type': 'append', 'messages': base},
        {'v': 1, 'type': 'patch',
         'updates': [{'id': base[5]['id'], 'message': {**base[5], 'text': 'updated'}}],
         'inserts': [{'after': base[1]['id'], 'message': inserted}]},
        {'v': 1, 'type': 'patch',
         'updates': [{'id': inserted['id'], 'message': {**inserted, 'text': 'updated again'}}],
         'inserts': [{'after': None, 'message': updated_tail}]},
    ]
    messages, summaries = disk_store._fold_blocks(blocks)
    assert summaries == []
    assert [message['id'] for message in messages] == [
        base[0]['id'], base[1]['id'], inserted['id'], base[2]['id'], base[3]['id'],
        base[4]['id'], base[5]['id'], base[6]['id'], base[7]['id'], updated_tail['id']]
    assert messages[2]['text'] == 'updated again'
    assert messages[6]['text'] == 'updated'
    with pytest.raises(ProjectError) as error:
        disk_store._fold_blocks([
            {'v': 1, 'type': 'append', 'messages': base},
            {'v': 1, 'type': 'patch',
             'updates': [{'id': str(uuid4()), 'message': {'id': str(uuid4())}}]},
        ])
    assert error.value.code == 'conversation_storage_corrupt'


def test_finish_uses_the_initiating_client_draft_partition(project_env):
    projects, pid, session = project_env
    conversations = Conversations(projects)
    conversations.update(pid, session, draft=Draft(draft='default secret'))
    turn_id = str(uuid4())
    started = conversations.update(pid, session, begin={'id': turn_id, 'role': 'user', 'text': 'hi'},
                                   client_id='client-a')
    assert started['draft'] == ''
    reply_id = str(uuid5(UUID(turn_id), 'assistant'))
    finished = conversations.update(
        pid, session,
        finish={'id': reply_id, 'role': 'assistant', 'text': 'ok', 'status': 'complete'},
        conversation_id=UUID(started['conversationId']), finish_turn_id=UUID(turn_id),
        client_id='client-a')
    assert finished['draft'] == ''
    reply = next(message for message in finished['messages'] if message['id'] == reply_id)
    assert reply['status'] == 'complete'


def test_background_dispatch_uses_queued_client_draft_partition(project_env):
    projects, pid, session = project_env
    conversations = Conversations(projects)
    conversations.update(pid, session, draft=Draft(draft='default secret'))
    conversations.update(pid, session, draft=Draft(draft='b draft'), client_id='client-b')
    turn_id = str(uuid4())
    started = conversations.update(pid, session, begin={'id': turn_id, 'role': 'user', 'text': 'one'},
                                   client_id='client-a')
    cid = UUID(started['conversationId'])
    queued_id = str(uuid4())
    conversations.queue(pid, session, {'id': queued_id, 'role': 'user', 'text': 'two'}, cid,
                        client_id='client-b')
    dispatched = conversations.dispatch(pid, session, session, cid,
                                        queued_clients={queued_id: 'client-b'})
    assert dispatched['message']['id'] == queued_id
    assert dispatched['conversation']['draft'] == 'b draft'


def test_failed_finish_publication_settles_reply_on_next_read(project_env, monkeypatch):
    projects, pid, session = project_env
    conversations = Conversations(projects)
    turn_id = str(uuid4())
    started = conversations.update(pid, session, begin={'id': turn_id, 'role': 'user', 'text': 'hi'})
    reply_id = str(uuid5(UUID(turn_id), 'assistant'))
    directory = projects._published_manifest(pid)[0]
    store = store_for(directory, pid)
    real_replace = local_projects._replace_json

    def fail_state(temporary, path):
        if path == store.state_file:
            raise OSError('finish state failed')
        real_replace(temporary, path)

    monkeypatch.setattr(local_projects, '_replace_json', fail_state)
    with pytest.raises(OSError, match='finish state failed'):
        conversations.update(
            pid, session,
            finish={'id': reply_id, 'role': 'assistant', 'text': 'ok', 'status': 'complete'},
            conversation_id=UUID(started['conversationId']), finish_turn_id=UUID(turn_id))
    monkeypatch.setattr(local_projects, '_replace_json', real_replace)
    settled = conversations.update(pid)
    reply = next(message for message in settled['messages'] if message['id'] == reply_id)
    assert reply['status'] == 'interrupted'


def test_memory_extraction_waits_for_active_conversation_publication(project_env, monkeypatch):
    projects, pid, session = project_env
    conversations = Conversations(projects)
    turn_id = str(uuid4())
    started = conversations.update(pid, session, begin={'id': turn_id, 'role': 'user', 'text': 'hello'})
    cid = started['conversationId']
    reply_id = str(uuid5(UUID(turn_id), 'assistant'))
    conversations.update(
        pid, session,
        finish={'id': reply_id, 'role': 'assistant', 'text': 'Done', 'status': 'complete'},
        conversation_id=UUID(cid), finish_turn_id=UUID(turn_id),
    )
    directory = projects._published_manifest(pid)[0]
    store = store_for(directory, pid)
    second_turn = str(uuid4())
    publishing, resume = threading.Event(), threading.Event()
    real_replace = local_projects._replace_json

    def pause_publish(temporary, path):
        if path == store.state_file and not publishing.is_set():
            publishing.set()
            assert resume.wait(10)
        real_replace(temporary, path)

    monkeypatch.setattr(local_projects, '_replace_json', pause_publish)
    request = MemoryRequest(
        conversation_id=UUID(cid), turn_id=UUID(turn_id), preferences={},
        config_fingerprint='sha256:' + '0' * 64, mode='shadow',
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(
            conversations.update, pid, session,
            begin={'id': second_turn, 'role': 'user', 'text': 'second'},
        )
        assert publishing.wait(5)
        assert store.journal_file.is_file()
        reader = pool.submit(conversations.record_memory, pid, request)
        try:
            with pytest.raises(TimeoutError):
                reader.result(timeout=0.25)
        finally:
            resume.set()
        assert any(message['id'] == second_turn for message in writer.result(timeout=5)['messages'])
        assert reader.result(timeout=5) is not None
    monkeypatch.setattr(local_projects, '_replace_json', real_replace)
    reopened = store_for(directory, pid)
    assert not reopened.journal_file.exists()
    assert [message['id'] for message in reopened.get(cid)['messages'] if message['role'] == 'user'] == [
        turn_id, second_turn]

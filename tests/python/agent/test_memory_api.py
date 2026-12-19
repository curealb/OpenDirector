from concurrent.futures import ThreadPoolExecutor
import json
import shutil
import time
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest

from opendirector.agent import memory as agent_memory
from opendirector.domain.creation.assets import AssetRef
from opendirector.domain.memory import MemoryEvidence, MemoryRecord, MemoryScope, MemoryState
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import recycle
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.memory_store import MemoryStore
from opendirector_api.main import create_app
from opendirector_api import memory as memory_api


pytestmark = pytest.mark.cpu

CONVERSATION_A = UUID('11111111-1111-1111-1111-111111111111')
CONVERSATION_B = UUID('22222222-2222-2222-2222-222222222222')
FINGERPRINT = 'sha256:' + 'a' * 64
OTHER_FINGERPRINT = 'sha256:' + 'b' * 64


def build_record(project_id, seq, *, kind='fact', status='active', text='note', conversation=CONVERSATION_A,
                 source='remember', asset_ref=None, config=FINGERPRINT, subject=None):
    return MemoryRecord(
        seq=seq,
        id=uuid4(),
        projectId=UUID(str(project_id)),
        kind=kind,
        status=status,
        scope=MemoryScope(),
        subject=subject or f'subject-{seq}',
        text=text,
        summary=text,
        evidence=(MemoryEvidence(
            turnId=uuid4(),
            conversationId=conversation,
            assetRef=asset_ref,
            configFingerprint=config,
            source=source,
        ),),
        confidence=0.5,
        source='test',
        createdAt='2026-01-01T00:00:00Z',
        updatedAt='2026-01-01T00:00:00Z',
    )


@pytest.fixture
def api(tmp_path, monkeypatch):
    session = str(uuid4())
    app = create_app(LocalProjects(tmp_path))
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    with TestClient(app, headers={
        'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session,
    }) as client:
        pid = str(uuid4())
        project = f'/api/creation/projects/{pid}'
        assert client.post(project + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': 'Memory API'}}).status_code == 200
        assert client.post(project + '/open').status_code == 200
        project_dir = next(tmp_path.glob('projects/*'))
        yield client, app, project, UUID(pid), project_dir, session


def test_default_off_and_missing_memory_return_empty_without_creating_directory(api, monkeypatch, tmp_path):
    client, _, project, pid, project_dir, _ = api
    monkeypatch.delenv('OPENDIRECTOR_MEMORY', raising=False)
    response = client.get(project + '/memory')
    assert response.status_code == 200
    assert response.json() == {'version': None, 'mode': 'off', 'records': [], 'stats': {}}
    assert not (project_dir / 'memory').exists()
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    response = client.get(project + '/memory')
    assert response.status_code == 200
    assert response.json() == {'version': None, 'mode': 'auto', 'records': [], 'stats': {}}
    assert not (project_dir / 'memory').exists()
    assert client.get(f'/api/creation/projects/{uuid4()}/memory').status_code == 404


def test_get_returns_version_records_stats_filters_and_computed_validity(api, monkeypatch):
    client, _, project, pid, project_dir, _ = api
    asset_command = {'type': 'asset.writeText', 'commandId': str(uuid4()), 'projectId': str(pid),
                     'payload': {'name': 'shot.md', 'text': 'wide'}}
    assert client.post(project + '/commands', json=asset_command).json()['status'] == 'applied'
    snapshot = client.get(project).json()
    asset = snapshot['assets'][0]
    project_asset_id = UUID(asset['id'])
    current_ref = AssetRef(assetId=project_asset_id, revision=asset['revision'],
                           fingerprint=asset['fingerprint'], kind=asset['kind'])
    stale_ref = AssetRef(assetId=project_asset_id, revision=asset['revision'],
                         fingerprint='sha256:' + '0' * 64, kind=asset['kind'])
    missing_ref = AssetRef(assetId=uuid4(), revision=1, fingerprint='sha256:' + '1' * 64, kind='image')
    store = MemoryStore(project_dir)
    records = [
        build_record(pid, 1, kind='preference', text='image → Model X', subject='model.image',
                     asset_ref=current_ref),
        build_record(pid, 2, kind='fact', status='candidate', text='candidate', conversation=CONVERSATION_B),
        build_record(pid, 3, kind='fact', text='stale asset', asset_ref=stale_ref),
        build_record(pid, 4, kind='fact', text='missing asset', asset_ref=missing_ref,
                     config=OTHER_FINGERPRINT),
    ]
    store.write_state(MemoryState(seq=4, version=agent_memory.memory_version(records),
                                  configFingerprint=FINGERPRINT))
    for item in records:
        store.append_record(item)
    before = {path.relative_to(store.directory): path.read_bytes()
              for path in store.directory.rglob('*') if path.is_file() and path.name != '.lock'}
    response = client.get(project + '/memory')
    assert response.status_code == 200
    body = response.json()
    assert body['mode'] == 'shadow'
    assert body['version'] == agent_memory.memory_version(records)
    assert body['stats']['seq'] == 4
    assert body['stats']['counts'] == {
        'active': 3, 'candidate': 1, 'superseded': 0, 'suppressed': 0, 'tombstone': 0,
    }
    assert body['stats']['configFingerprint'] == FINGERPRINT
    rows = {row['text']: row for row in body['records']}
    assert rows['image → Model X']['validity'] == 'current'
    assert rows['stale asset']['validity'] == 'stale'
    assert rows['missing asset']['validity'] == 'missing'
    assert rows['missing asset']['configMismatch'] is True
    assert rows['candidate']['configMismatch'] is False
    assert [row['text'] for row in body['records']] == [
        'missing asset', 'stale asset', 'candidate', 'image → Model X',
    ]
    filtered = client.get(project + '/memory', params={'status': 'candidate'}).json()
    assert [row['text'] for row in filtered['records']] == ['candidate']
    by_kind = client.get(project + '/memory', params={'kind': 'preference'}).json()
    assert [row['text'] for row in by_kind['records']] == ['image → Model X']
    by_conversation = client.get(project + '/memory', params={'conversationId': str(CONVERSATION_B)}).json()
    assert [row['text'] for row in by_conversation['records']] == ['candidate']
    limited = client.get(project + '/memory', params={'limit': 1}).json()
    assert len(limited['records']) == 1
    after = {path.relative_to(store.directory): path.read_bytes()
             for path in store.directory.rglob('*') if path.is_file() and path.name != '.lock'}
    assert after == before
    assert not list(store.directory.glob('*.tmp')) and not list(store.directory.glob('.opendirector-*.tmp'))


def test_get_degraded_read_for_corrupt_tail_unknown_schema_and_damaged_state(api):
    client, _, project, pid, project_dir, _ = api
    store = MemoryStore(project_dir)
    store.append_record(build_record(pid, 1, kind='preference', text='active rule'))
    with store.records_path.open('a', encoding='utf-8') as stream:
        stream.write('{"v":1,"seq":2,"partial"')
    tail = client.get(project + '/memory')
    assert tail.status_code == 200
    body = tail.json()
    assert body['mode'] == 'shadow'
    assert [row['text'] for row in body['records']] == ['active rule']
    assert body['version'].startswith('sha256:')
    corrupt_bytes = store.records_path.read_bytes()
    damaged = json.loads(json.dumps(body))
    assert damaged['records'][0]['text'] == 'active rule'
    store.state_path.write_text('{broken', encoding='utf-8')
    damaged_state = client.get(project + '/memory')
    assert damaged_state.status_code == 200
    assert damaged_state.json()['records'][0]['validity'] == 'current'
    assert damaged_state.json()['stats']['configFingerprint'] is None
    store.records_path.write_text('{"v":9,"seq":1}\n', encoding='utf-8')
    unknown_bytes = store.records_path.read_bytes()
    unknown = client.get(project + '/memory')
    assert unknown.status_code == 200
    assert unknown.json() == {'version': None, 'mode': 'shadow', 'records': [], 'stats': {}}
    assert store.records_path.read_bytes() == unknown_bytes
    assert tail.status_code == 200 and corrupt_bytes != unknown_bytes


def test_get_degrades_to_empty_for_symlinked_memory_directory(api, tmp_path):
    client, _, project, _, project_dir, _ = api
    target = tmp_path / 'memory-outside'
    target.mkdir()
    (project_dir / 'memory').symlink_to(target, target_is_directory=True)
    response = client.get(project + '/memory')
    assert response.status_code == 200
    assert response.json() == {'version': None, 'mode': 'shadow', 'records': [], 'stats': {}}
    assert list(target.iterdir()) == []


def test_get_read_retries_once_on_transient_resolution_failure(api, monkeypatch):
    client, _, project, _, _, _ = api
    original = CreationProjects._navigation_basis
    calls = {'count': 0}

    def flaky(self, project_id):
        calls['count'] += 1
        if calls['count'] == 1:
            raise ProjectError('temporarily moved', 404)
        return original(self, project_id)

    monkeypatch.setattr(CreationProjects, '_navigation_basis', flaky)
    response = client.get(project + '/memory')
    assert response.status_code == 200
    assert calls['count'] == 2
    monkeypatch.setattr(CreationProjects, '_navigation_basis',
                        lambda self, project_id: (_ for _ in ()).throw(ProjectError('gone', 404)))
    missing = client.get(project + '/memory')
    assert missing.status_code == 404


def test_memory_get_reads_stale_publication_journal_without_recovery(api, monkeypatch):
    client, _, project, pid, project_dir, _ = api
    store = MemoryStore(project_dir)
    store.append_record(build_record(pid, 1, kind='preference', text='active rule'))
    original_checkpoint = CreationProjects._checkpoint

    def interrupt(self, stage):
        if stage == 'bundle_written':
            raise ProjectError('simulated publication interruption', 409, code='storage_unavailable')
        return original_checkpoint(self, stage)

    monkeypatch.setattr(CreationProjects, '_checkpoint', interrupt)
    command = {'type': 'canvas.show', 'commandId': str(uuid4()), 'projectId': str(pid), 'payload': {'item': {
        'id': str(uuid4()), 'projectId': str(pid), 'kind': 'text', 'title': 'Interrupted',
        'binding': {'role': 'empty'}}}}
    failed = client.post(project + '/commands', json=command)
    assert failed.status_code >= 400
    journal = next(pid_path for pid_path in project_dir.parent.parent.rglob(f'{pid}.json'))
    assert journal.exists()
    journal_before = journal.read_bytes()
    files_before = {path.relative_to(project_dir).as_posix(): path.read_bytes()
                    for path in project_dir.rglob('*') if path.is_file()}

    def forbidden_transaction(*args, **kwargs):
        raise AssertionError('GET must not enter local.transaction()')

    original_transaction = LocalProjects.transaction
    monkeypatch.setattr(LocalProjects, 'transaction', forbidden_transaction)
    try:
        response = client.get(project + '/memory')
    finally:
        monkeypatch.setattr(LocalProjects, 'transaction', original_transaction)
    assert response.status_code == 200, response.text
    assert response.json()['mode'] == 'shadow'
    assert [row['text'] for row in response.json()['records']] == ['active rule']
    assert journal.read_bytes() == journal_before
    files_after = {path.relative_to(project_dir).as_posix(): path.read_bytes()
                   for path in project_dir.rglob('*') if path.is_file()}
    assert files_after == files_before


def test_memory_get_rejects_ambiguous_publication_journal(api, monkeypatch):
    client, _, project, pid, project_dir, _ = api
    store = MemoryStore(project_dir)
    store.append_record(build_record(pid, 1, kind='preference', text='active rule'))
    original_checkpoint = CreationProjects._checkpoint

    def interrupt(self, stage):
        if stage == 'bundle_written':
            raise ProjectError('simulated publication interruption', 409, code='storage_unavailable')
        return original_checkpoint(self, stage)

    monkeypatch.setattr(CreationProjects, '_checkpoint', interrupt)
    command_id = uuid4()
    command = {'type': 'canvas.show', 'commandId': str(command_id), 'projectId': str(pid), 'payload': {'item': {
        'id': str(uuid4()), 'projectId': str(pid), 'kind': 'text', 'title': 'Ambiguous',
        'binding': {'role': 'empty'}}}}
    failed = client.post(project + '/commands', json=command)
    assert failed.status_code >= 400
    duplicate = project_dir.parent / f'.opendirector-creation-{pid.hex}-{command_id.hex}'
    shutil.copytree(project_dir, duplicate)
    response = client.get(project + '/memory')
    assert response.status_code == 409
    assert response.json()['code'] == 'storage_unavailable'


def test_memory_get_remains_readable_during_publication_rename(api, monkeypatch):
    client, _, project, pid, project_dir, _ = api
    store = MemoryStore(project_dir)
    store.append_record(build_record(pid, 1, kind='preference', text='active rule'))
    journaled, resume = threading_event_pair()
    original = CreationProjects._checkpoint

    def pause(self, stage):
        if stage == 'bundle_written':
            journaled.set()
            assert resume.wait(10)
        return original(self, stage)

    monkeypatch.setattr(CreationProjects, '_checkpoint', pause)
    command = {'type': 'canvas.show', 'commandId': str(uuid4()), 'projectId': str(pid), 'payload': {'item': {
        'id': str(uuid4()), 'projectId': str(pid), 'kind': 'text', 'title': 'Writing',
        'binding': {'role': 'empty'}}}}
    with ThreadPoolExecutor() as pool:
        publication = pool.submit(client.post, project + '/commands', json=command)
        try:
            assert journaled.wait(5)
            response = client.get(project + '/memory')
            assert response.status_code == 200, response.text
            assert [row['text'] for row in response.json()['records']] == ['active rule']
            concurrent = client.put(project + '/assistant/draft', json={'draft': 'Concurrent edit'})
            assert concurrent.status_code == 200 and concurrent.json()['draft'] == 'Concurrent edit'
        finally:
            resume.set()
        assert publication.result(timeout=5).json()['status'] == 'applied'
    assert client.get(project + '/memory').status_code == 200
    assert client.put(project + '/assistant/draft', json={'draft': 'After publication'}).status_code == 200


def threading_event_pair():
    from threading import Event
    return Event(), Event()


def test_delete_and_suppress_are_leased_and_idempotent(api):
    client, _, project, pid, project_dir, session = api
    store = MemoryStore(project_dir)
    first = build_record(pid, 1, kind='preference', text='first')
    second = build_record(pid, 2, kind='fact', text='second')
    store.append_record(first)
    store.append_record(second)
    url = project + f'/memory/{first.id}'
    missing_header = client.request('DELETE', url, headers={'X-OpenDirector-Session': ''})
    assert missing_header.status_code == 422
    wrong_session = client.delete(url, headers={'X-OpenDirector-Session': str(uuid4())})
    assert wrong_session.status_code == 409
    assert wrong_session.json()['code'] == 'session_expired'
    tombstone = client.delete(url)
    assert tombstone.status_code == 200, tombstone.text
    body = tombstone.json()
    assert body['id'] == str(first.id) and body['status'] == 'tombstone'
    assert body['idempotent'] is False and body['record']['status'] == 'tombstone'
    bytes_after_first = store.records_path.read_bytes()
    repeated = client.delete(url)
    assert repeated.status_code == 200
    assert repeated.json()['idempotent'] is True
    assert repeated.json()['status'] == 'tombstone'
    assert repeated.json()['version'] == body['version']
    assert store.records_path.read_bytes() == bytes_after_first
    suppress_url = project + f'/memory/{second.id}/suppress'
    suppressed = client.post(suppress_url)
    assert suppressed.status_code == 200
    assert suppressed.json()['status'] == 'suppressed' and suppressed.json()['idempotent'] is False
    bytes_after_suppress = store.records_path.read_bytes()
    suppressed_again = client.post(suppress_url)
    assert suppressed_again.json()['idempotent'] is True
    assert suppressed_again.json()['version'] == suppressed.json()['version']
    assert store.records_path.read_bytes() == bytes_after_suppress
    listed = client.get(project + '/memory').json()
    statuses = {row['id']: row['status'] for row in listed['records']}
    assert statuses == {str(first.id): 'tombstone', str(second.id): 'suppressed'}
    assert {row['evidence'][0]['conversationId'] for row in listed['records']} == {str(CONVERSATION_A)}
    unknown = client.delete(project + f'/memory/{uuid4()}')
    assert unknown.status_code == 404
    assert unknown.json()['code'] == 'missing_object'
    other_pid = str(uuid4())
    other_project = f'/api/creation/projects/{other_pid}'
    assert client.post(other_project + '/commands', json={'type': 'project.create', 'projectId': other_pid,
        'commandId': str(uuid4()), 'payload': {'name': 'Other'}}).status_code == 200
    assert client.post(other_project + '/open').status_code == 200
    assert client.delete(other_project + f'/memory/{first.id}').status_code == 404
    assert client.get(project + '/memory').status_code == 200


def test_transition_rejects_symlinked_memory_directory(api, tmp_path):
    client, _, project, _, project_dir, _ = api
    target = tmp_path / 'memory-transition-outside'
    target.mkdir()
    try:
        (project_dir / 'memory').symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip('the platform does not create symbolic links for this user')
    response = client.delete(project + f'/memory/{uuid4()}')
    assert response.status_code == 409
    assert list(target.iterdir()) == []


def test_transition_waits_for_memory_lock_without_holding_catalog_lock(api):
    client, _, project, pid, project_dir, _ = api
    store = MemoryStore(project_dir)
    record = build_record(pid, 1, kind='fact', text='pending delete')
    store.append_record(record)
    store.lock.acquire(timeout=0)
    pool = ThreadPoolExecutor()
    try:
        pending = pool.submit(client.delete, project + f'/memory/{record.id}')
        time.sleep(0.2)
        started = time.monotonic()
        draft = client.put(project + '/assistant/draft', json={'draft': 'Concurrent edit'})
        elapsed = time.monotonic() - started
        assert draft.status_code == 200, draft.text
        assert elapsed < 5
        assert not pending.done()
    finally:
        store.lock.release()
    result = pending.result(timeout=10)
    pool.shutdown()
    assert result.status_code == 200, result.text
    assert result.json()['status'] == 'tombstone'


def test_transition_does_not_recreate_a_trashed_project(api, monkeypatch):
    client, _, project, pid, project_dir, session = api
    store = MemoryStore(project_dir)
    record = build_record(pid, 1, kind='fact', text='pending delete')
    store.append_record(record)
    monkeypatch.setattr(recycle, 'recyclable', lambda path: False)
    monkeypatch.setattr(recycle, 'remove', lambda path, *, recoverable: shutil.rmtree(path))
    store.lock.acquire(timeout=0)
    pool = ThreadPoolExecutor()
    try:
        pending = pool.submit(client.delete, project + f'/memory/{record.id}')
        time.sleep(0.2)
        assert not pending.done()
        assert client.delete('/api/creation/sessions/' + session).status_code == 200
        revision = client.get(project).json()['project']['revision']
        trashed = client.post(project + '/commands', json={
            'type': 'project.trash',
            'commandId': str(uuid4()),
            'projectId': str(pid),
            'payload': {},
            'expectedVersions': [{'objectType': 'project', 'id': str(pid), 'revision': revision}],
        })
        assert trashed.status_code == 200, trashed.text
        assert trashed.json()['status'] != 'rejected', trashed.text
        assert not project_dir.exists()
    finally:
        store.lock.release()
    result = pending.result(timeout=10)
    pool.shutdown()
    assert result.status_code in {404, 409}
    time.sleep(0.2)
    assert not project_dir.exists()


def test_records_do_not_leak_between_projects(api):
    client, _, project, pid, project_dir, _ = api
    store = MemoryStore(project_dir)
    store.append_record(build_record(pid, 1, kind='preference', text='project one rule'))
    other_pid = str(uuid4())
    other_project = f'/api/creation/projects/{other_pid}'
    assert client.post(other_project + '/commands', json={'type': 'project.create', 'projectId': other_pid,
        'commandId': str(uuid4()), 'payload': {'name': 'Second'}}).status_code == 200
    assert client.post(other_project + '/open').status_code == 200
    assert client.get(other_project + '/memory').json() == {
        'version': None, 'mode': 'shadow', 'records': [], 'stats': {},
    }
    assert [row['text'] for row in client.get(project + '/memory').json()['records']] == ['project one rule']


def test_off_mode_delete_and_suppress_do_not_touch_sidecar(api, monkeypatch):
    client, _, project, pid, project_dir, _ = api
    store = MemoryStore(project_dir)
    first = build_record(pid, 1, kind='preference', text='first')
    second = build_record(pid, 2, kind='fact', text='second')
    store.append_record(first)
    store.append_record(second)
    monkeypatch.delenv('OPENDIRECTOR_MEMORY', raising=False)
    before = {path.relative_to(project_dir).as_posix(): path.read_bytes()
              for path in project_dir.rglob('*') if path.is_file()}

    def forbidden(*args, **kwargs):
        raise AssertionError('off mode must not construct a memory store')

    monkeypatch.setattr(memory_api, 'MemoryStore', forbidden)
    tombstone = client.delete(project + f'/memory/{first.id}')
    assert tombstone.status_code == 200, tombstone.text
    assert tombstone.json() == {
        'id': str(first.id), 'status': 'tombstone', 'idempotent': True, 'version': None, 'record': None,
    }
    suppressed = client.post(project + f'/memory/{second.id}/suppress')
    assert suppressed.status_code == 200, suppressed.text
    assert suppressed.json() == {
        'id': str(second.id), 'status': 'suppressed', 'idempotent': True, 'version': None, 'record': None,
    }
    after = {path.relative_to(project_dir).as_posix(): path.read_bytes()
             for path in project_dir.rglob('*') if path.is_file()}
    assert after == before
    assert not (store.directory / '.lock').exists()


def test_off_mode_hides_existing_memory_without_reading_or_writing(api, monkeypatch):
    client, _, project, pid, project_dir, _ = api
    store = MemoryStore(project_dir)
    store.append_record(build_record(pid, 1, kind='preference', text='kept'))
    monkeypatch.delenv('OPENDIRECTOR_MEMORY', raising=False)
    before = store.records_path.read_bytes()
    response = client.get(project + '/memory')
    assert response.json() == {'version': None, 'mode': 'off', 'records': [], 'stats': {}}
    assert store.records_path.read_bytes() == before

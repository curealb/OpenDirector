"""Real filesystem commits, process interruption and file/receipt consistency."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
import shutil
import sqlite3
from threading import Event
import time
from legacy_fixtures import legacy_project
from project_paths import project_dir
from uuid import uuid4

from filelock import FileLock
import pytest

from capabilities import requires_posix

from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.project import ProjectSnapshot
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import creation_projects
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects, read_json


pytestmark = pytest.mark.cpu


@pytest.fixture
def unrecycled(monkeypatch):
    """Delete through the filesystem so tests never touch the machine recycle bin."""
    monkeypatch.setattr(creation_projects.recycle, 'remove',
                        lambda path, *, recoverable: shutil.rmtree(path))


def request(project_id, kind='project.create', *, versions=(), **payload):
    return parse_command(dict(commandId=uuid4(), projectId=project_id, type=kind, payload=payload,
                              expectedVersions=versions))


def version(kind, object_id, revision=1):
    return dict(objectType=kind, id=object_id, revision=revision)


def create(store, name='Example'):
    command = request(uuid4(), name=name)
    receipt = store.execute(command)
    assert receipt.status == 'applied'
    return command


def rename(command, name='Renamed', revision=1):
    return request(command.projectId, 'project.rename', name=name,
                   versions=[version('project', command.projectId, revision)])


def trash(command, revision=1):
    return request(command.projectId, 'project.trash',
                   versions=[version('project', command.projectId, revision)])


@pytest.fixture
def projects(tmp_path):
    return CreationProjects(LocalProjects(tmp_path))


def restarted(projects):
    return CreationProjects(LocalProjects(projects.local.repository))


def assert_committed(store, command, *, name, cursor):
    snapshot = store.snapshot(command.projectId)
    receipt = store.receipt(command.projectId, command.commandId)
    changes = store.changes(command.projectId)
    assert snapshot.project.name == name
    assert snapshot.eventCursor == receipt.eventCursor == changes['currentCursor'] == cursor
    assert len([event for event in changes['events'] if event.commandId == command.commandId]) == 1
    return receipt


def fail_at(store, stage):
    def checkpoint(current):
        if current == stage:
            raise OSError(f'injected crash at {stage}')
    store._checkpoint = checkpoint


def test_new_project_reopens_without_changing_existing_project_storage(projects):
    assert not projects.root.exists()
    legacy = legacy_project(projects.local)
    legacy_bytes = (Path(legacy['path']) / 'project.json').read_bytes()
    command = create(projects)
    reloaded = restarted(projects)
    assert_committed(reloaded, command, name='Example', cursor=1)
    assert reloaded.execute(command) == projects.receipt(command.projectId, command.commandId)
    assert len(reloaded.list_projects()['projects']) == 1
    assert (Path(legacy['path']) / 'project.json').read_bytes() == legacy_bytes


@pytest.mark.parametrize('stage', ['journaled', 'directory_ready', 'bundle_written', 'directory_moved', 'published', 'finished'])
def test_creation_recovers_from_each_file_commit_checkpoint(projects, stage):
    command = request(uuid4(), name='Recover me')
    fail_at(projects, stage)
    with pytest.raises(OSError):
        projects.execute(command)
    restored = restarted(projects)
    receipt = assert_committed(restored, command, name='Recover me', cursor=1)
    assert restored.execute(command) == receipt
    assert len(restored.list_projects()['projects']) == 1
    assert list(restored.intents.glob('*.json')) == []


@pytest.mark.parametrize('stage', ['journaled', 'directory_ready', 'bundle_written', 'directory_moved', 'published', 'finished'])
@pytest.mark.parametrize('name', ['Renamed', 'example'])
def test_rename_recovers_with_snapshot_receipt_and_outbox_together(projects, stage, name):
    original = create(projects)
    command = rename(original, name)
    marker = project_dir(projects, original.projectId) / 'keep.txt'
    marker.write_text('user-owned data')
    fail_at(projects, stage)
    with pytest.raises(OSError):
        projects.execute(command)
    restored = restarted(projects)
    receipt = assert_committed(restored, command, name=name, cursor=2)
    assert restored.execute(command) == receipt
    assert restored.receipt(original.projectId, original.commandId).eventCursor == 1
    assert (project_dir(restored, original.projectId) / 'keep.txt').read_text() == 'user-owned data'
    assert [path.name for path in restored.root.iterdir()] == [str(original.projectId)]
    assert list(restored.intents.glob('*.json')) == []


def test_query_finishes_pending_publication_before_exposing_a_result(projects):
    created = create(projects)
    command = rename(created)
    fail_at(projects, 'bundle_written')
    with pytest.raises(OSError):
        projects.execute(command)
    # Immutable receipt bytes exist, but the old manifest still points at C1.
    manifest = read_json(project_dir(projects, created.projectId) / 'project.json')
    assert manifest['head'] == str(created.commandId)
    projects._checkpoint = lambda stage: None
    receipt = assert_committed(projects, command, name='Renamed', cursor=2)
    assert projects.execute(command) == receipt


def test_idempotency_precedes_version_and_session_checks(projects):
    created = create(projects)
    command = rename(created)
    original_receipt = projects.execute(command)
    projects.execute(rename(created, name='Third', revision=2))
    session = str(uuid4())
    projects.open(created.projectId, session)
    # Original expected revision is stale and project is currently open.
    assert projects.execute(command) == original_receipt
    assert projects.snapshot(created.projectId).project.name == 'Third'
    forged = parse_command({**command.model_dump(), 'payload': dict(name='Different')})
    with pytest.raises(ProjectError) as error:
        projects.execute(forged)
    assert error.value.status == 409 and error.value.code == 'command_conflict'
    assert projects.snapshot(created.projectId).project.name == 'Third'


def test_version_rejections_and_noops_are_durable_without_change_events(projects):
    created = create(projects)
    stale = rename(created, revision=9)
    rejected = projects.execute(stale)
    assert rejected.status == 'rejected' and rejected.issues[0].code == 'revision_conflict'
    assert projects.snapshot(created.projectId).project.revision == 1
    noop = rename(created, name='Example')
    assert projects.execute(noop).status == 'noop'
    projects.execute(rename(created))
    again = restarted(projects)
    assert again.execute(stale) == rejected
    assert len(again.changes(created.projectId)['events']) == 2
    assert again.receipt(created.projectId, noop.commandId).eventCursor == 1


@pytest.mark.parametrize('name', ['', '../escape', 'CON', 'a:b', 'abc.', '.opendirector-reserved'])
def test_invalid_creation_names_never_write_a_journal_or_project(projects, name):
    # Empty names already fail at the contract boundary.
    with pytest.raises((ProjectError, ValueError)):
        projects.execute(request(uuid4(), name=name))
    assert not projects.root.exists()
    assert not projects.intents.exists()


def test_name_conflicts_and_case_only_renames_preserve_files(projects):
    original = create(projects, 'Film')
    existing = create(projects, 'Existing')
    assert projects.execute(rename(original, 'existing')).status == 'rejected'
    with pytest.raises(ProjectError):
        create(projects, 'film')
    assert projects.execute(rename(original, 'film')).status == 'applied'
    assert {path.name for path in projects.root.iterdir()} == {str(existing.projectId), str(original.projectId)}
    assert projects.snapshot(original.projectId).project.name == 'film'


@pytest.mark.parametrize('operation', ['create', 'rename'])
def test_recovering_rename_reserves_its_target_name(projects, monkeypatch, operation):
    first = create(projects, 'First')
    second = create(projects, 'Second')
    reader, competitor = restarted(projects), restarted(projects)
    pending = rename(first, 'Next')
    fail_at(projects, 'journaled')
    with pytest.raises(OSError, match='injected crash'):
        projects.execute(pending)

    recovering, resume = Event(), Event()
    transaction = reader.local.transaction

    @contextmanager
    def pause_before_catalog():
        recovering.set()
        assert resume.wait(10)
        with transaction() as db:
            yield db

    monkeypatch.setattr(reader.local, 'transaction', pause_before_catalog)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(reader.snapshot, first.projectId)
        try:
            assert recovering.wait(5)
            if operation == 'create':
                with pytest.raises(ProjectError) as conflict:
                    competitor.execute(request(uuid4(), name='NEXT'))
                assert conflict.value.status == 409
            else:
                assert competitor.execute(rename(second, 'NEXT')).status == 'rejected'
            create(competitor, 'Unrelated')
        finally:
            resume.set()
        assert future.result(timeout=5).project.name == 'Next'

    reopened = restarted(projects)
    assert_committed(reopened, pending, name='Next', cursor=2)
    catalog = reopened.list_projects()
    assert not catalog['warnings']
    assert [item['name'] for item in catalog['projects']] == ['Next', 'Second', 'Unrelated']


def test_leases_expiry_external_moves_and_closed_rename_guards(projects):
    created = create(projects)
    session, other = str(uuid4()), str(uuid4())
    projects.open(created.projectId, session)
    with pytest.raises(ProjectError, match='其他窗口') as busy:
        projects.open(created.projectId, other)
    # Another window is not a lock timeout: it must not share the retryable code.
    assert busy.value.code == 'project_open_elsewhere'
    with pytest.raises(ProjectError, match='关闭'):
        projects.execute(rename(created))
    project_dir(projects, created.projectId).rename(projects.root / 'Moved outside app')
    with pytest.raises(ProjectError, match='应用外改名'):
        projects.heartbeat(session, created.projectId)
    projects.local.release(session)
    projects.open(created.projectId, other)
    with projects.local.transaction() as db:
        db.execute('UPDATE sessions SET expires=0')
    assert projects.execute(rename(created)).status == 'applied'
    assert projects.snapshot(created.projectId).project.name == 'Renamed'


def test_reopening_a_persistent_editor_reuses_the_lease(projects):
    created = create(projects)
    session = str(uuid4())
    projects.open(created.projectId, session, persistent=True)
    with projects.local.transaction() as db:
        project = dict(id=str(created.projectId), path=str(project_dir(projects, created.projectId)))
        assert projects.local.acquire_edit_lease(db, project, session, persistent=True)
        assert db.total_changes == 0
    _, state = projects.open_canvas(created.projectId, str(uuid4()), allow_preview=True)
    assert state == {"mode": "preview"}
    assert projects.editing_state(created.projectId, session) == {"mode": "edit"}


def test_navigation_reuses_index_and_rechecks_external_directory_changes(projects, monkeypatch):
    created = create(projects, 'Indexed')
    projects.list_projects(navigation=True)
    original = projects._scan
    scans = []

    def scan():
        scans.append(True)
        return original()

    monkeypatch.setattr(projects, '_scan', scan)
    session = str(uuid4())
    opened, _ = projects.open_canvas(created.projectId, session, allow_preview=True)
    assert opened.project.id == created.projectId and scans == []
    copy = projects.root / 'External copy'
    copy.mkdir()
    shutil.copyfile(project_dir(projects, created.projectId) / 'project.json', copy / 'project.json')
    with pytest.raises(ProjectError) as conflict:
        projects.open_canvas(created.projectId, session, allow_preview=True)
    assert conflict.value.status == 409 and scans


def test_duplicate_ids_unknown_projects_and_legacy_formats_are_rejected(projects):
    legacy = legacy_project(projects.local)
    legacy_before = (Path(legacy['path']) / 'project.json').read_bytes()
    with pytest.raises(ProjectError) as error:
        projects.snapshot(legacy['id'])
    assert error.value.code == 'unsupported_format'
    with pytest.raises(ProjectError):
        projects.execute(request(legacy['id'], name='Take over'))
    assert (Path(legacy['path']) / 'project.json').read_bytes() == legacy_before
    with pytest.raises(ProjectError) as error:
        projects.snapshot(uuid4())
    assert error.value.status == 404
    created = create(projects)
    created_dir = project_dir(projects, created.projectId)
    shutil.copytree(created_dir, projects.root / 'Copy')
    listing = projects.list_projects()
    assert not listing['projects']
    assert {item['name'] for item in listing['unreadable']} == {str(created.projectId), 'Copy', 'Legacy'}
    with pytest.raises(ProjectError, match='同标识'):
        projects.snapshot(created.projectId)


def test_cleanup_unreadable_removes_only_invalid_project_directories(projects, unrecycled):
    valid = create(projects)
    damaged = create(projects, 'Damaged')
    damaged_dir = project_dir(projects, damaged.projectId)
    (damaged_dir / 'commits' / f'{damaged.commandId}.json').write_text('{broken')
    legacy = legacy_project(projects.local)
    broken = projects.root / 'Broken'
    broken.mkdir()
    (broken / 'project.json').write_text('{broken')
    ordinary = projects.root / 'Ordinary files'
    ordinary.mkdir()
    (ordinary / 'keep.txt').write_text('keep')
    temporary = projects.root / '.opendirector-old'
    temporary.mkdir()
    (temporary / 'project.json').write_text('{broken')

    listing = projects.list_projects()
    assert [item['name'] for item in listing['projects']] == ['Example']
    assert {item['name'] for item in listing['unreadable']} == {'Broken', 'Damaged', 'Legacy'}
    assert next(item for item in listing['unreadable'] if item['name'] == 'Broken')['id'] is None

    result = projects.cleanup_unreadable()
    assert set(result['removed']) == {'Broken', 'Damaged', 'Legacy'}
    assert result['failed'] == []
    assert not damaged_dir.exists()
    assert (project_dir(projects, valid.projectId) / 'project.json').exists()
    assert (ordinary / 'keep.txt').read_text() == 'keep'
    assert temporary.is_dir()
    assert not broken.exists() and not Path(legacy['path']).exists()
    final = projects.list_projects()
    assert [item['name'] for item in final['projects']] == ['Example']
    assert final['unreadable'] == [] and final['warnings'] == []


def test_cleanup_unreadable_reports_partial_failures_and_preserves_files(projects, monkeypatch):
    disposable = legacy_project(projects.local, 'Disposable')
    recycle_failure = legacy_project(projects.local, 'Recycle failure')
    runtime_root = projects.local.state_dir / 'agent-work'
    runtime_work = {}
    for name, entry in (('Disposable', disposable), ('Recycle failure', recycle_failure)):
        turn = uuid4()
        work = runtime_root / str(entry['id']) / str(turn) / 'work'
        work.mkdir(parents=True)
        (work / 'keep.txt').write_text('keep')
        sessions = Path(entry['path']) / 'agent-runs' / 'pi-sessions' / str(uuid4())
        sessions.mkdir(parents=True)
        (sessions / 'session.json').write_text(json.dumps({'sessionId': 's', 'selection': {},
            'messages': 2, 'workTurnId': str(turn)}))
        runtime_work[name] = work
    blocked = Path(legacy_project(projects.local, 'Blocked')['path'])
    tasks = blocked / 'tool-tasks'
    tasks.mkdir()
    (tasks / 'running.json').write_text(json.dumps(dict(status='running')))
    opened = legacy_project(projects.local, 'Open')
    with projects.local.transaction() as db:
        db.execute('INSERT INTO sessions(id,project_id,expires,path) VALUES (?,?,?,?)',
                   (str(uuid4()), opened['id'], 9999999999, opened['path']))

    def remove(path, *, recoverable):
        if path.name == 'Recycle failure':
            raise OSError('模拟回收站失败，文件已保留。')
        shutil.rmtree(path)
    monkeypatch.setattr(creation_projects.recycle, 'remove', remove)

    result = projects.cleanup_unreadable()
    assert result['removed'] == ['Disposable']
    assert {item['name'] for item in result['failed']} == {'Blocked', 'Open', 'Recycle failure'}
    assert not Path(disposable['path']).exists()
    assert runtime_work['Disposable'].is_dir()
    assert (Path(recycle_failure['path']) / 'project.json').exists()
    assert runtime_work['Recycle failure'].is_dir()
    assert Path(opened['path']).is_dir()
    assert (tasks / 'running.json').exists()
    assert {item['name'] for item in projects.list_projects()['unreadable']} == {'Blocked', 'Open', 'Recycle failure'}


def test_cleanup_unreadable_removes_pending_recovery_journal(projects, unrecycled):
    created = create(projects)
    created_dir = project_dir(projects, created.projectId)
    command = rename(created)
    fail_at(projects, 'journaled')
    with pytest.raises(OSError):
        projects.execute(command)
    journal = projects.intents / f'{created.projectId}.json'
    journal.write_text('{broken')
    restored = restarted(projects)
    assert [item['name'] for item in restored.list_projects()['unreadable']] == ['Example']

    result = restored.cleanup_unreadable()
    assert result == dict(removed=['Example'], failed=[])
    assert not journal.exists()
    final = restored.list_projects()
    assert final['projects'] == [] and final['unreadable'] == [] and final['warnings'] == []


def test_future_format_is_not_overwritten_or_read_as_an_empty_project(projects):
    created = create(projects)
    file = project_dir(projects, created.projectId) / 'project.json'
    raw = read_json(file)
    raw['formatVersion'] = 99
    file.write_text(json.dumps(raw))
    before = file.read_bytes()
    with pytest.raises(ProjectError) as error:
        projects.execute(rename(created))
    assert error.value.code == 'unsupported_format'
    assert file.read_bytes() == before


def test_unrecoverable_commit_blocks_queries_but_preserves_other_projects(projects):
    created = create(projects)
    other = create(projects, 'Other')
    command = rename(created)
    fail_at(projects, 'journaled')
    with pytest.raises(OSError):
        projects.execute(command)
    # External modification after the durable intent must never be overwritten.
    head = project_dir(projects, created.projectId) / 'commits' / f'{created.commandId}.json'
    data = read_json(head)
    data['snapshot']['project']['revision'] = 2
    head.write_text(json.dumps(data))
    before = head.read_bytes()
    restored = restarted(projects)
    for read in [lambda: restored.snapshot(created.projectId),
                 lambda: restored.receipt(created.projectId, command.commandId),
                 lambda: restored.changes(created.projectId)]:
        with pytest.raises(ProjectError) as error:
            read()
        assert error.value.code == 'storage_unavailable'
    assert head.read_bytes() == before
    assert restored.snapshot(other.projectId).project.name == 'Other'
    assert len(restored.list_projects()['projects']) == 1
    assert restored.list_projects()['warnings']


def test_corrupt_journal_is_retained_without_exposing_a_partial_snapshot(projects):
    created = create(projects)
    command = rename(created)
    fail_at(projects, 'journaled')
    with pytest.raises(OSError):
        projects.execute(command)
    journal = projects.intents / f'{created.projectId}.json'
    journal.write_text('{broken')
    restored = restarted(projects)
    with pytest.raises(ProjectError):
        restored.snapshot(created.projectId)
    assert journal.read_text() == '{broken'
    assert project_dir(projects, created.projectId).is_dir()


@pytest.mark.parametrize('damage', ['{broken', '{"record": {}}', 'wrong_project'])
def test_bad_journal_does_not_block_another_projects_recovery(projects, damage):
    broken = create(projects, 'Broken')
    healthy = create(projects, 'Healthy')
    pending = rename(healthy, 'Recovered')
    fail_at(projects, 'journaled')
    with pytest.raises(OSError, match='injected crash'):
        projects.execute(pending)
    if damage == 'wrong_project':
        damage = projects._journal(healthy.projectId).read_text()
    journal = projects._journal(broken.projectId)
    journal.write_text(damage)

    restored = restarted(projects)
    assert_committed(restored, pending, name='Recovered', cursor=2)
    assert [item['id'] for item in restored.list_projects()['unreadable']] == [str(broken.projectId)]
    other = create(restored, 'Other')
    assert restored.execute(rename(other, 'Another')).status == 'applied'
    with pytest.raises(ProjectError):
        restored.snapshot(broken.projectId)
    assert journal.read_text() == damage


def test_destination_appearing_during_recovery_is_never_overwritten(projects):
    command = request(uuid4(), name='New')
    fail_at(projects, 'bundle_written')
    with pytest.raises(OSError):
        projects.execute(command)
    target = projects.root / str(command.projectId)
    target.mkdir()
    marker = target / 'keep'
    marker.write_text('external directory')
    restored = restarted(projects)
    with pytest.raises(ProjectError):
        restored.snapshot(command.projectId)
    assert marker.read_text() == 'external directory'
    marker.unlink()
    target.rmdir()
    assert restored.snapshot(command.projectId).project.name == 'New'


@requires_posix()
def test_symlinks_and_missing_commit_records_are_not_followed_or_replaced(projects, tmp_path):
    from process_helpers import directory_link
    created = create(projects)
    commits = project_dir(projects, created.projectId) / 'commits'
    file = commits / f'{created.commandId}.json'
    outside = tmp_path / 'outside.json'
    outside.write_bytes(file.read_bytes())
    file.unlink()
    if os.name == 'nt':
        redirected = tmp_path / 'outside-commits'
        commits.rename(redirected)
        (redirected / file.name).write_bytes(outside.read_bytes())
        directory_link(commits, redirected)
    else:
        file.symlink_to(outside)
    with pytest.raises(ProjectError, match='符号链接'):
        projects.snapshot(created.projectId)
    if os.name == 'nt':
        commits.rmdir()
        commits.mkdir()
        assert (redirected / file.name).read_bytes() == outside.read_bytes()
    else:
        file.unlink()
    with pytest.raises(ProjectError, match='缺失或损坏'):
        projects.snapshot(created.projectId)
    assert json.loads(outside.read_text())['receipt']['status'] == 'applied'


@pytest.mark.parametrize('change', ['in_place', 'replacement', 'missing'])
@pytest.mark.skipif(os.name == 'nt', reason='Commit signature caching requires POSIX change time')
def test_cached_history_still_detects_changed_ancestor_with_same_size_and_mtime(projects, monkeypatch, change):
    from opendirector.infrastructure import creation_commit_log as module
    created = create(projects)
    projects.execute(rename(created))
    projects.changes(created.projectId)
    reads = []
    original = module.read_json
    def reading(path):
        if path.parent.name == 'commits':
            reads.append(path)
        return original(path)
    monkeypatch.setattr(module, 'read_json', reading)
    assert projects.changes(created.projectId)['currentCursor'] == 2
    assert reads == []  # Validated records are reused, but every file is still checked.
    ancestor = project_dir(projects, created.projectId) / 'commits' / f'{created.commandId}.json'
    stat = ancestor.stat()
    if change == 'missing':
        ancestor.unlink()
    else:
        damaged = ancestor.read_bytes().replace(b'Example', b'Corrupt', 1)
        assert len(damaged) == stat.st_size
        if change == 'replacement':
            temporary = ancestor.with_suffix('.tmp')
            temporary.write_bytes(damaged)
            temporary.replace(ancestor)
        else:
            ancestor.write_bytes(damaged)
        os.utime(ancestor, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with pytest.raises(ProjectError, match='缺失或损坏'):
        projects.changes(created.projectId)


@pytest.mark.skipif(os.name == 'nt', reason='Commit signature caching requires POSIX change time')
@pytest.mark.merge
def test_long_history_is_validated_from_disk_only_once(projects, monkeypatch):
    # Each read validates the whole chain; a cache smaller than the history
    # would reparse every record on every read of a long project.
    from opendirector.infrastructure import creation_commit_log as module
    created = create(projects)
    for revision in range(1, 200):
        assert projects.execute(rename(created, f'Renamed {revision}', revision)).status == 'applied'
    projects.snapshot(created.projectId)
    reads = []
    original = module.read_json
    def reading(path):
        if path.parent.name == 'commits':
            reads.append(path)
        return original(path)
    monkeypatch.setattr(module, 'read_json', reading)
    assert projects.snapshot(created.projectId).project.name == 'Renamed 199'
    assert reads == []


def test_returned_snapshots_and_history_cannot_mutate_record_cache(projects):
    created = create(projects)
    session = str(uuid4())
    projects.open(created.projectId, session)
    operation = request(created.projectId, 'editor.create', document=dict(
        id=uuid4(), projectId=created.projectId, kind='media_edit',
        data=dict(tool='image-hd', parameters={'scale': 2})))
    assert projects.execute(operation, session=session).status == 'applied'
    projects.snapshot(created.projectId).editorDocuments[0].data.parameters['scale'] = 99
    projects.history(created.projectId)[0].snapshot.editorDocuments[0].data.parameters['scale'] = 88
    projects.open(created.projectId, session).editorDocuments[0].data.parameters['scale'] = 77
    assert projects.snapshot(created.projectId).editorDocuments[0].data.parameters == {'scale': 2}


@pytest.mark.parametrize('victim', ['head', 'ancestor'])
def test_byte_verified_cache_detects_rewrites_with_unchanged_file_signature(projects, monkeypatch, victim):
    projects._verify_record_bytes = True  # Windows strategy, exercised on every OS.
    created = create(projects)
    renamed = rename(created)
    projects.execute(renamed)
    key = renamed.commandId if victim == 'head' else created.commandId
    file = project_dir(projects, created.projectId) / 'commits' / f'{key}.json'
    from opendirector.infrastructure import creation_commit_log
    signature = creation_commit_log._file_signature(file)
    original_signature = creation_commit_log._file_signature
    monkeypatch.setattr(creation_commit_log, '_file_signature',
        lambda path: signature if path == file else original_signature(path))
    projects.history_index(created.projectId)
    original = creation_projects.CommitRecord.model_validate_json
    decoded = []
    def decode(raw, **kwargs):
        decoded.append(1)
        return original(raw, **kwargs)
    monkeypatch.setattr(creation_projects.CommitRecord, 'model_validate_json', decode)
    projects.history_index(created.projectId)
    assert decoded == []  # Warm Windows reads verify bytes without re-parsing snapshots.
    raw = file.read_bytes()
    assert raw.startswith(b'{')
    file.write_bytes(b'!' + raw[1:])  # Invalid JSON with the same size.
    # ctime is creation time on Windows and mtime can be restored externally.
    # A matching signature must not cause a stale cached record to be trusted.
    with pytest.raises(ProjectError, match='缺失或损坏'):
        if victim == 'head':
            projects.snapshot(created.projectId)
        else:
            projects.history_index(created.projectId)


def test_public_history_copies_do_not_hold_catalog_lock(projects, monkeypatch):
    import threading
    created = create(projects)
    projects.execute(rename(created))
    copying, release = threading.Event(), threading.Event()
    original = creation_projects.CommitRecord.model_copy
    def copy_record(self, **kwargs):
        copying.set()
        assert release.wait(3)
        return original(self, **kwargs)
    monkeypatch.setattr(creation_projects.CommitRecord, 'model_copy', copy_record)
    with ThreadPoolExecutor(max_workers=2) as executor:
        pending = executor.submit(projects.history, created.projectId)
        try:
            assert copying.wait(3)
            snapshot = executor.submit(projects.snapshot, created.projectId).result(timeout=1)
            assert snapshot.project.name == 'Renamed'
        finally:
            release.set()
        assert pending.result(timeout=3)[0].snapshot.project.name == 'Renamed'


def test_storage_commit_checks_object_versions_and_replays_without_rerunning_service(projects):
    created = create(projects)
    session = str(uuid4())
    projects.open(created.projectId, session)
    item_id = uuid4()
    item = dict(id=item_id, projectId=created.projectId, kind='image', binding=dict(role='empty'))
    command = request(created.projectId, 'canvas.show', item=item)
    calls = []
    def apply(snapshot):
        calls.append(1)
        return ProjectSnapshot.model_validate({**snapshot.model_dump(), 'canvasItems': [item]})
    receipt = projects.commit(command, apply, session=session)
    assert receipt.changed[0].objectType == 'canvas_item'
    projects.local.release(session)
    assert projects.commit(command, apply) == receipt
    assert calls == [1]
    projects.open(created.projectId, session)
    stale = request(created.projectId, 'canvas.hide', itemId=item_id, versions=[version('canvas_item', item_id)])
    def invalid_revision(snapshot):
        data = snapshot.model_dump()
        data['canvasItems'][0]['visible'] = False
        return ProjectSnapshot.model_validate(data)
    assert projects.commit(stale, invalid_revision, session=session).issues[0].code == 'revision_conflict'
    assert projects.snapshot(created.projectId).canvasItems[0].visible


def test_concurrent_same_revision_commands_have_one_winner(projects):
    created = create(projects)
    commands = [rename(created, 'First'), rename(created, 'Second')]
    def execute(command):
        return CreationProjects(LocalProjects(projects.local.repository)).execute(command)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(execute, commands))
    assert sorted(result.status for result in results) == ['applied', 'rejected']
    assert projects.snapshot(created.projectId).project.revision == 2
    assert len(projects.changes(created.projectId)['events']) == 2


def test_caught_up_poll_uses_the_cached_head_without_replaying_history(projects, monkeypatch):
    created = create(projects)
    projects.execute(rename(created))
    warm = projects.changes(created.projectId)
    def no_history(*_):
        raise AssertionError('history replayed')
    monkeypatch.setattr(projects, '_load', no_history)
    caught_up = projects.changes(created.projectId, after=warm['currentCursor'])
    assert caught_up == dict(events=[], nextCursor=warm['currentCursor'],
                             currentCursor=warm['currentCursor'], hasMore=False)


def test_paginated_outbox_has_no_duplicate_or_skipped_events(projects):
    created = create(projects)
    for revision in range(1, 4):
        projects.execute(rename(created, f'Name {revision}', revision=revision))
    first = projects.changes(created.projectId, limit=2)
    second = projects.changes(created.projectId, after=first['nextCursor'], limit=2)
    assert [event.cursor for event in [*first['events'], *second['events']]] == [1, 2, 3, 4]
    assert first['hasMore'] and not second['hasMore']
    assert not projects.changes(created.projectId, after=4)['events']
    with pytest.raises(ProjectError):
        projects.changes(created.projectId, after=5)


@pytest.mark.parametrize('file_kind', ['journal', 'bundle', 'manifest'])
def test_real_file_write_failure_preserves_recoverable_intent(projects, monkeypatch, file_kind):
    from opendirector.infrastructure import creation_records
    created = create(projects)
    command = rename(created)
    original = creation_records.write_json
    def fail_write(path, value):
        matches = (path.parent == projects.intents if file_kind == 'journal' else
                   path.name == f'{command.commandId}.json' if file_kind == 'bundle' else path.name == 'project.json')
        if matches:
            raise OSError('simulated disk full')
        original(path, value)
    monkeypatch.setattr(creation_records, 'write_json', fail_write)
    with pytest.raises(OSError):
        projects.execute(command)
    monkeypatch.setattr(creation_records, 'write_json', original)
    restored = restarted(projects)
    if file_kind == 'journal':
        assert restored.snapshot(created.projectId).project.name == 'Example'
        with pytest.raises(ProjectError) as error:
            restored.receipt(created.projectId, command.commandId)
        assert error.value.status == 404
    else:
        assert_committed(restored, command, name='Renamed', cursor=2)
    assert restored.execute(command).status == 'applied'


def test_active_jobs_prevent_trash_and_background_completion_survives_closed_window(projects):
    fixture = json.loads((Path(__file__).resolve().parents[2] / 'fixtures/creation-project.json').read_text())
    created = request(fixture['project']['id'], name=fixture['project']['name'])
    projects.execute(created)
    session = str(uuid4())
    projects.open(created.projectId, session)
    fixture['assets'] = [asset for asset in fixture['assets'] if asset['provenance']['source'] != 'generated']
    fixture['results'] = []
    fixture['generationSpecs'][0]['currentResultId'] = None
    fixture['jobs'][0].update(status='queued', phase='queued', asset=None, recovery='submit')
    fixture['eventCursor'] = 1
    seed = request(created.projectId, 'generationSpec.create', spec=fixture['generationSpecs'][0])
    receipt = projects.commit(seed, lambda before: ProjectSnapshot.model_validate(fixture), session=session)
    assert receipt.status == 'accepted' and len(receipt.jobIds) == 1
    projects.local.release(session)
    with pytest.raises(ProjectError, match='生成素材'):
        projects.execute(trash(created))
    job_id = fixture['jobs'][0]['id']
    completed = request(created.projectId, 'job.cancel', jobId=job_id, versions=[version('job', job_id)])
    def cancel(before):
        data = before.model_dump()
        data['jobs'][0].update(status='cancelled', revision=2, cancelRequested=True)
        return ProjectSnapshot.model_validate(data)
    # A client source cannot bypass the closed session.
    with pytest.raises(ProjectError, match='会话'):
        projects.commit(completed, cancel)
    assert projects.commit(completed, cancel, source='background').status == 'applied'
    assert projects.changes(created.projectId)['events'][-1].source == 'background'
    assert projects.execute(rename(created)).status == 'applied'


def test_delete_requires_a_closed_project_and_removes_it_from_the_list(projects, unrecycled):
    created = create(projects)
    directory = project_dir(projects, created.projectId)
    removal = trash(created)
    session = str(uuid4())
    projects.open(created.projectId, session)
    with pytest.raises(ProjectError, match='关闭工程后再删除'):
        projects.execute(removal)
    assert (directory / 'project.json').exists()
    projects.local.release(session)

    receipt = projects.execute(removal)
    assert receipt.status == 'noop'
    assert not directory.exists()
    assert projects.list_projects()['projects'] == []
    assert restarted(projects).list_projects()['projects'] == []
    with pytest.raises(ProjectError) as missing:
        projects.snapshot(created.projectId)
    assert missing.value.status == 404
    # A lost response reports the project as gone instead of resurrecting it.
    with pytest.raises(ProjectError) as repeated:
        projects.execute(trash(created))
    assert repeated.value.status == 404
    # The name is free again.
    reused = create(projects, 'Example')
    assert projects.snapshot(reused.projectId).project.name == 'Example'


def test_delete_mode_reports_the_platform_recycle_bin(projects, monkeypatch):
    assert projects.delete_mode in {'recycle_bin', 'permanent'}
    monkeypatch.setattr(creation_projects.recycle, 'recyclable', lambda path: False)
    assert projects.delete_mode == 'permanent'
    monkeypatch.setattr(creation_projects.recycle, 'recyclable', lambda path: True)
    assert projects.delete_mode == 'recycle_bin'


def test_a_deletion_that_cannot_reach_the_recycle_bin_keeps_the_project(projects, monkeypatch):
    created = create(projects)
    seen = {}
    def refuse(path, *, recoverable):
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(ProjectError, match='同名'):
                pool.submit(create, projects, 'example').result(timeout=3)
        seen['recoverable'] = recoverable
        raise OSError('项目未能移入回收站（Shell 返回 124），工程文件已保留。')
    monkeypatch.setattr(creation_projects.recycle, 'recyclable', lambda path: True)
    monkeypatch.setattr(creation_projects.recycle, 'remove', refuse)
    assert projects.delete_mode == 'recycle_bin'
    with pytest.raises(ProjectError, match='回收站') as refused:
        projects.execute(trash(created))
    assert refused.value.status == 409 and refused.value.code == 'storage_unavailable'
    assert seen['recoverable'] is True
    # Nothing was deleted, the project stays openable and a retry can succeed.
    assert projects.snapshot(created.projectId).project.name == 'Example'
    directory = project_dir(projects, created.projectId)
    monkeypatch.setattr(creation_projects.recycle, 'remove',
                        lambda path, *, recoverable: shutil.rmtree(path))
    assert projects.execute(trash(created)).status == 'noop'
    assert not directory.exists()


def seed_runtime_scope(projects, project_id):
    scope = projects.local.state_dir / 'agent-work' / str(project_id)
    work = scope / str(uuid4()) / 'work'
    work.mkdir(parents=True)
    (work / 'keep.txt').write_text('keep')
    return scope


def test_a_permanent_delete_drops_the_runtime_scope(projects, monkeypatch):
    created = create(projects)
    directory = project_dir(projects, created.projectId)
    scope = seed_runtime_scope(projects, created.projectId)
    monkeypatch.setattr(creation_projects.recycle, 'recyclable', lambda path: False)
    monkeypatch.setattr(creation_projects.recycle, 'remove',
                        lambda path, *, recoverable: shutil.rmtree(path))

    assert projects.execute(trash(created)).status == 'noop'
    assert not directory.exists()
    assert not scope.exists()


def test_a_failed_delete_keeps_the_runtime_scope(projects, monkeypatch):
    created = create(projects)
    scope = seed_runtime_scope(projects, created.projectId)
    monkeypatch.setattr(creation_projects.recycle, 'recyclable', lambda path: False)

    def refuse(path, *, recoverable):
        raise OSError('模拟删除失败。')
    monkeypatch.setattr(creation_projects.recycle, 'remove', refuse)

    with pytest.raises(ProjectError, match='删除失败'):
        projects.execute(trash(created))
    assert not (projects.root / str(created.projectId)).exists()
    assert len(list(projects.root.glob('.opendirector-trash-*'))) == 1
    assert scope.is_dir()


def test_a_failed_runtime_scope_cleanup_after_permanent_delete_retries_at_startup(projects, monkeypatch):
    from opendirector.infrastructure import agent_work

    created = create(projects)
    directory = project_dir(projects, created.projectId)
    scope = seed_runtime_scope(projects, created.projectId)
    monkeypatch.setattr(creation_projects.recycle, 'recyclable', lambda path: False)
    monkeypatch.setattr(creation_projects.recycle, 'remove',
                        lambda path, *, recoverable: shutil.rmtree(path))
    original_delete = agent_work._delete

    def refuse_scope(path):
        if path == scope:
            raise PermissionError(str(path))
        return original_delete(path)

    monkeypatch.setattr(agent_work, '_delete', refuse_scope)
    assert projects.execute(trash(created)).status == 'noop'
    assert not directory.exists()
    assert scope.is_dir()
    runtime_root = projects.local.state_dir / 'agent-work'
    pending_file = runtime_root / 'pending-removals.json'
    assert json.loads(pending_file.read_text(encoding='utf-8')) == {'projects': [str(created.projectId)]}

    monkeypatch.setattr(agent_work, '_delete', original_delete)
    summary = agent_work.prune_all(projects.root, runtime_root)
    assert summary['removedProjects'] == 1
    assert not scope.exists()
    assert not pending_file.exists()


def test_a_recoverable_delete_keeps_the_runtime_scope(projects, monkeypatch):
    created = create(projects)
    directory = project_dir(projects, created.projectId)
    scope = seed_runtime_scope(projects, created.projectId)
    monkeypatch.setattr(creation_projects.recycle, 'recyclable', lambda path: True)
    monkeypatch.setattr(creation_projects.recycle, 'remove',
                        lambda path, *, recoverable: shutil.rmtree(path))

    assert projects.execute(trash(created)).status == 'noop'
    assert not directory.exists()
    assert scope.is_dir()
    assert not (projects.local.state_dir / 'agent-work' / 'pending-removals.json').exists()


def test_restore_from_trash_is_not_offered(projects, unrecycled):
    created = create(projects)
    projects.execute(trash(created))
    with pytest.raises(ProjectError) as unsupported:
        projects.execute(request(created.projectId, 'project.restore',
                                 versions=[version('project', created.projectId)]))
    assert unsupported.value.status == 501


def test_unversioned_internal_writes_and_unknown_schema_versions_preserve_prior_state(projects):
    created = create(projects)
    command = request(created.projectId, 'asset.writeText', name='text.txt', text='text')
    def wrong_scope(before):
        data = before.model_dump()
        data['project']['revision'] = 2
        return ProjectSnapshot.model_validate(data)
    rejected = projects.commit(command, wrong_scope, source='background')
    assert rejected.status == 'rejected' and rejected.issues[0].code == 'revision_conflict'
    assert projects.snapshot(created.projectId).project.revision == 1
    file = project_dir(projects, created.projectId) / 'commits' / f'{command.commandId}.json'
    raw = read_json(file)
    raw['schemaVersion'] = 99
    file.write_text(json.dumps(raw))
    with pytest.raises(ProjectError, match='缺失或损坏'):
        projects.snapshot(created.projectId)


@pytest.mark.parametrize('failure', ['validation', 'value', 'project'])
def test_rejected_commit_reports_reason_and_preserves_snapshot(projects, failure):
    created = create(projects)
    before = projects.snapshot(created.projectId)
    command = rename(created)

    def reject(snapshot):
        if failure == 'validation':
            return snapshot.model_copy(update={'project': snapshot.project.model_copy(update={'revision': 0})})
        if failure == 'value':
            raise ValueError('Generation requires a configured model')
        raise ProjectError('Selected model is unavailable')

    receipt = projects.commit(command, reject, source='background')
    assert receipt.status == 'rejected'
    issue = receipt.issues[0]
    if failure == 'validation':
        assert issue.field == 'project.revision'
        assert 'project.revision' in issue.message
        assert 'greater than or equal to 1' in issue.message
    else:
        assert issue.message == ('Generation requires a configured model' if failure == 'value'
                                 else 'Selected model is unavailable')
    assert projects.snapshot(created.projectId) == before
    assert projects.commit(command, reject, source='background') == receipt


def test_list_projects_scans_directories_and_manifests_once(projects, monkeypatch):
    for index in range(8):
        create(projects, f'Project {index}')
    scans, manifests = [], []
    from opendirector.infrastructure import creation_catalog
    original_scan = creation_projects.CreationProjects._scan
    original_read = creation_catalog.read_json

    def scanning(self):
        scans.append(1)
        return original_scan(self)

    def reading(path):
        if path.name == 'project.json':
            manifests.append(path)
        return original_read(path)

    monkeypatch.setattr(creation_projects.CreationProjects, '_scan', scanning)
    monkeypatch.setattr(creation_catalog, 'read_json', reading)
    cold = restarted(projects)
    first = cold.list_projects()
    assert len(first['projects']) == 8
    assert len(scans) == 1 and len(manifests) == 8
    scans.clear(), manifests.clear()
    assert cold.list_projects() == first
    assert len(scans) == 1 and len(manifests) == (8 if os.name == 'nt' else 0)


def test_unrelated_canvas_reads_during_journaled_commit(projects, monkeypatch):
    from threading import Event

    writing = create(projects, 'Writing')
    reading = create(projects, 'Reading')
    journaled, resume = Event(), Event()

    def pause(stage):
        if stage == 'journaled':
            journaled.set()
            assert resume.wait(10)

    monkeypatch.setattr(projects, '_checkpoint', pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        change = pool.submit(projects.execute, rename(writing, 'After publication'))
        try:
            assert journaled.wait(5)
            snapshot = pool.submit(projects.snapshot, reading.projectId).result(timeout=2)
            assert snapshot.project.name == 'Reading' and snapshot.eventCursor == 1
            view = pool.submit(projects.view, reading.projectId, uuid4()).result(timeout=2)
            assert view.projectId == reading.projectId
        finally:
            resume.set()
        assert change.result(timeout=5).status == 'applied'
    assert projects.snapshot(writing.projectId).project.name == 'After publication'


def test_publication_pause_allows_another_process_to_open_and_save(projects, monkeypatch):
    from filelock import Timeout
    from threading import Event

    writing = create(projects, 'Writing')
    reading = create(projects, 'Reading')
    other = restarted(projects)
    session_a, session_b = str(uuid4()), str(uuid4())
    projects.open(writing.projectId, session_a)

    def show(project):
        return request(project.projectId, 'canvas.show', item=dict(
            id=uuid4(), projectId=project.projectId, kind='text',
            title='Saved', binding=dict(role='empty')))

    command_a, command_b = show(writing), show(reading)
    journaled, resume = Event(), Event()

    def pause(stage):
        if stage == 'bundle_written':
            journaled.set()
            assert resume.wait(10)

    monkeypatch.setattr(projects, '_checkpoint', pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        change = pool.submit(projects.execute, command_a, session=session_a)
        try:
            assert journaled.wait(5)
            assert not change.done()
            assert other._manifest(project_dir(projects, writing.projectId)).head == writing.commandId
            opened, state = other.open_canvas(reading.projectId, session_b, allow_preview=True)
            assert state['mode'] == 'edit' and opened.eventCursor == 1
            assert other.execute(command_b, session=session_b).status == 'applied'
            assert other.snapshot(reading.projectId).canvasItems[0].title == 'Saved'
            assert not change.done()

            stable = other.snapshot(writing.projectId)
            assert stable.eventCursor == 1 and not stable.canvasItems
            with pytest.raises(Timeout):
                other.open_canvas(writing.projectId, session_b, allow_preview=True)
        finally:
            resume.set()
        receipt = change.result(timeout=5)

    assert receipt.status == 'applied'
    assert other.snapshot(writing.projectId).canvasItems[0].title == 'Saved'
    assert other.execute(command_a, session=session_a) == receipt


def test_list_projects_still_checks_the_manifest_name_against_the_head(projects):
    created = create(projects)
    manifest_file = project_dir(projects, created.projectId) / 'project.json'
    manifest = read_json(manifest_file)
    manifest['name'] = 'Different'
    manifest_file.write_text(json.dumps(manifest))
    listing = projects.list_projects()
    assert listing['projects'] == []
    assert [item['name'] for item in listing['unreadable']] == ['Different']
    assert listing['unreadable'][0]['id'] == str(created.projectId)
    assert listing['unreadable'][0]['path'] == str(manifest_file.parent)
    assert listing['warnings']


def test_cold_snapshot_parses_only_the_head_then_history_validates_the_chain(projects, monkeypatch):
    created = create(projects)
    for revision in range(1, 30):
        assert projects.execute(rename(created, f'Renamed {revision}', revision)).status == 'applied'
    cold = restarted(projects)
    monkeypatch.setattr(cold, '_schedule_warm', lambda *arguments: None)
    decoded = []
    original_json = creation_projects.CommitRecord.model_validate_json
    original_model = creation_projects.CommitRecord.model_validate

    def decode_json(raw, **kwargs):
        decoded.append(1)
        return original_json(raw, **kwargs)

    def decode(value, **kwargs):
        decoded.append(1)
        return original_model(value, **kwargs)

    monkeypatch.setattr(creation_projects.CommitRecord, 'model_validate_json', decode_json)
    monkeypatch.setattr(creation_projects.CommitRecord, 'model_validate', decode)
    assert cold.snapshot(created.projectId).project.name == 'Renamed 29'
    assert len(decoded) == 1  # Opening reads the head record only.
    decoded.clear()
    assert len(cold.records(created.projectId)) == 30
    assert len(decoded) == 29  # History still replays every ancestor once.


def test_trash_removes_without_replaying_history_or_writing_a_commit(projects, monkeypatch):
    created = create(projects)
    for revision in range(1, 12):
        assert projects.execute(rename(created, f'Renamed {revision}', revision)).status == 'applied'
    directory = project_dir(projects, created.projectId)
    cold = restarted(projects)
    monkeypatch.setattr(cold, '_schedule_warm', lambda *arguments: None)
    monkeypatch.setattr(cold, '_history', lambda *arguments: pytest.fail('history replayed for a delete'))
    seen = {}

    def remove(path, *, recoverable):
        seen['commits'] = sorted(item.name for item in (path / 'commits').glob('*.json'))
        shutil.rmtree(path)

    monkeypatch.setattr(creation_projects.recycle, 'remove', remove)
    removal = trash(created, revision=12)
    receipt = cold.execute(removal)
    assert receipt.status == 'noop' and receipt.commandId == removal.commandId
    # Twelve commits existed before the delete; no throwaway commit was added.
    assert len(seen['commits']) == 12 and f'{removal.commandId}.json' not in seen['commits']
    assert not directory.exists()
    assert cold.list_projects()['projects'] == []
    with pytest.raises(ProjectError) as missing:
        cold.snapshot(created.projectId)
    assert missing.value.status == 404
    with pytest.raises(ProjectError) as repeated:
        cold.execute(removal)
    assert repeated.value.status == 404
    assert create(cold, 'Renamed 11').projectId != created.projectId  # name reusable


def test_rejected_trash_is_a_durable_receipt_after_validating_ancestry(projects, monkeypatch):
    created = create(projects)
    projects.execute(rename(created))
    cold = restarted(projects)
    monkeypatch.setattr(cold, '_schedule_warm', lambda *arguments: None)
    histories = []
    original = cold._history

    def history(path, manifest):
        histories.append(1)
        return original(path, manifest)

    monkeypatch.setattr(cold, '_history', history)
    stale = trash(created, revision=1)
    receipt = cold.execute(stale)
    assert receipt.status == 'rejected' and receipt.issues[0].code == 'revision_conflict'
    # A rejected trash still moves the head, so the ancestry behind the
    # head-only read must be proven before the receipt is published.
    assert len(histories) == 1
    assert cold.snapshot(created.projectId).project.name == 'Renamed'
    assert cold.execute(stale) == receipt  # Existing commit is the replay; no chain read.
    assert len(histories) == 1


def test_rejected_trash_on_a_corrupt_chain_publishes_nothing_and_still_allows_delete(
        projects, monkeypatch, unrecycled):
    created = create(projects)
    projects.execute(rename(created))
    directory = project_dir(projects, created.projectId)
    ancestor = directory / 'commits' / f'{created.commandId}.json'
    ancestor.write_bytes(ancestor.read_bytes().replace(b'Example', b'Corrupt', 1))
    cold = restarted(projects)
    monkeypatch.setattr(cold, '_schedule_warm', lambda *arguments: None)
    with pytest.raises(ProjectError) as blocked:
        cold.execute(trash(created, revision=1))  # Stale revision would publish a receipt.
    assert blocked.value.code == 'storage_unavailable'
    # Validation happens before the journal is written, so recovery is not
    # blocked and nothing was published on top of the corrupt chain.
    assert list(cold.intents.glob('*.json')) == []
    assert cold.snapshot(created.projectId).project.name == 'Renamed'
    with pytest.raises(ProjectError):
        cold.records(created.projectId)
    receipt = cold.execute(trash(created, revision=2))
    assert receipt.status == 'noop'
    assert not directory.exists()


def test_first_autosave_after_a_cold_open_reuses_the_warmed_chain(projects, monkeypatch):
    created = create(projects)
    for revision in range(1, 20):
        assert projects.execute(rename(created, f'Renamed {revision}', revision)).status == 'applied'
    cold = restarted(projects)
    # Opening the canvas serves the head and starts exactly one background validation.
    session = str(uuid4())
    assert cold.open(created.projectId, session).project.name == 'Renamed 19'
    cold.local.release(session)
    with cold._warm_lock:
        assert len(cold._warming) <= 1
    deadline = time.monotonic() + 10
    while True:
        with cold._warm_lock:
            warming = dict(cold._warming)
        if not warming:
            break
        assert time.monotonic() < deadline, 'background history validation did not finish'
        for event in warming.values():
            event.wait(0.05)
    decoded = []
    original_json = creation_projects.CommitRecord.model_validate_json
    original_model = creation_projects.CommitRecord.model_validate
    monkeypatch.setattr(creation_projects.CommitRecord, 'model_validate_json',
                        lambda raw, **kwargs: (decoded.append(1), original_json(raw, **kwargs))[1])
    monkeypatch.setattr(creation_projects.CommitRecord, 'model_validate',
                        lambda value, **kwargs: (decoded.append(1), original_model(value, **kwargs))[1])
    receipt = cold.execute(rename(created, 'Saved', revision=20))
    assert receipt.status == 'applied'
    assert decoded == []  # The warmed ancestors are trusted; only a new record is built.


def test_write_replays_outside_catalog_lock_and_rechecks_changed_head(projects, monkeypatch):
    created = create(projects)
    planned = rename(created, 'Final', revision=2)
    intervening = rename(created, 'Intervening', revision=1)
    history = projects._history
    scanned = []

    def advance(path, manifest):
        assert not projects.local.lock.is_locked
        records = history(path, manifest)
        scanned.append(manifest.head)
        if len(scanned) == 1:
            assert projects.execute(intervening).status == 'applied'
        return records

    monkeypatch.setattr(projects, '_history', advance)
    assert projects.execute(planned).status == 'applied'
    assert scanned == [created.commandId, created.commandId, intervening.commandId]
    assert projects.snapshot(created.projectId).project.name == 'Final'


@pytest.mark.parametrize('read', ['receipt', 'changes'])
def test_commit_reads_keep_their_original_basis_during_online_rename(projects, monkeypatch, read):
    created = create(projects)
    moved = rename(created)
    history = projects._history
    scanned = []

    def relocate(path, manifest):
        scanned.append(path.name)
        if len(scanned) == 1:
            assert projects.execute(moved).status == 'applied'
        return history(path, manifest)

    monkeypatch.setattr(projects, '_history', relocate)
    if read == 'receipt':
        assert projects.receipt(created.projectId, created.commandId).status == 'applied'
    else:
        changes = projects.changes(created.projectId)
        assert changes['currentCursor'] == 1
        assert [event.commandId for event in changes['events']] == [created.commandId]
    assert set(scanned) == {str(created.projectId)}
    latest = projects.changes(created.projectId, after=1)
    assert [event.commandId for event in latest['events']] == [moved.commandId]


def test_plain_snapshot_reads_do_not_warm_history_in_the_background(projects, monkeypatch):
    # Job scans call snapshot() for every project; that must not validate every
    # chain in the background the way opening a canvas does.
    created = create(projects)
    projects.execute(rename(created))
    cold = restarted(projects)
    scheduled = []
    monkeypatch.setattr(cold, '_schedule_warm', lambda *arguments: scheduled.append(arguments))
    assert cold.snapshot(created.projectId).project.name == 'Renamed'
    assert scheduled == []


def test_caught_up_changes_joins_the_open_warm(projects, monkeypatch):
    """A cold open's warm and the subscriber's caught-up poll share one replay.

    The poll used to replay the chain again while holding the catalog lock.
    It now waits for the in-flight warm outside that lock and then trusts the
    validated head.
    """
    import threading
    from filelock import Timeout

    created = create(projects)
    for revision in range(1, 12):
        assert projects.execute(rename(created, f'Renamed {revision}', revision)).status == 'applied'
    cold = restarted(projects)
    started, release, waited = threading.Event(), threading.Event(), threading.Event()
    calls = []
    original = cold._history
    real_await = cold._await_warm

    def blocking_history(path, manifest):
        calls.append(threading.current_thread().name)
        started.set()
        assert release.wait(5)
        return original(path, manifest)

    def await_warm(project_id, head, timeout=30):
        with cold._warm_lock:
            assert (str(project_id), str(head)) in cold._warming
        waited.set()
        return real_await(project_id, head, timeout)

    monkeypatch.setattr(cold, '_history', blocking_history)
    monkeypatch.setattr(cold, '_await_warm', await_warm)
    session = str(uuid4())
    opened = cold.open(created.projectId, session)
    assert started.wait(5)
    with ThreadPoolExecutor(max_workers=1) as executor:
        poll = executor.submit(cold.changes, created.projectId, after=opened.eventCursor)
        assert waited.wait(5)
        assert not poll.done()
        assert calls == ['creation-history-warm']
        # The wait is outside the catalog lock, so another save can still take it.
        try:
            cold.local.lock.acquire(timeout=1)
        except Timeout:
            raise AssertionError('caught-up changes held the catalog lock while joining the warm')
        else:
            cold.local.lock.release()
        release.set()
        result = poll.result(timeout=10)
    assert result['events'] == []
    assert result['currentCursor'] == opened.eventCursor
    assert calls == ['creation-history-warm']


def test_failed_warm_is_retried_and_a_start_failure_does_not_stick(projects, monkeypatch):
    import threading
    created = create(projects)
    assert projects.execute(rename(created)).status == 'applied'
    cold = restarted(projects)
    head = str(cold.head(created.projectId))
    key = (str(created.projectId), head)
    original = cold._history
    calls = []

    def flaky(path, manifest):
        calls.append(1)
        if len(calls) == 1:
            raise ProjectError('transient', 409, code='storage_unavailable')
        return original(path, manifest)

    monkeypatch.setattr(cold, '_history', flaky)
    session = str(uuid4())
    cold.open(created.projectId, session)

    def wait_idle():
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with cold._warm_lock:
                pending = list(cold._warming.values())
            if not pending:
                return
            for event in pending:
                event.wait(0.05)
        raise AssertionError('background history validation did not finish')

    wait_idle()
    assert key not in cold._warmed
    assert calls == [1]
    cold.open(created.projectId, session)
    wait_idle()
    assert key in cold._warmed
    assert calls == [1, 1]

    class Boom(threading.Thread):
        def start(self):
            raise RuntimeError('cannot start')

    cold._warmed.pop(key, None)
    monkeypatch.setattr(creation_projects.threading, 'Thread', Boom)
    path, manifest = cold._read_manifest(created.projectId)
    with pytest.raises(RuntimeError, match='cannot start'):
        cold._schedule_warm(path, manifest)
    assert key not in cold._warming
    started = time.monotonic()
    cold._await_warm(created.projectId, head, timeout=30)
    assert time.monotonic() - started < 1


def test_commit_does_not_wait_for_a_warm_of_an_older_head(projects):
    import threading
    created = create(projects)
    assert projects.execute(rename(created)).status == 'applied'
    cold = restarted(projects)
    stale = threading.Event()
    # The create commit is an ancestor. A warm still proving it must not block
    # a save of the current head.
    cold._warming[(str(created.projectId), str(created.commandId))] = stale
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            receipt = executor.submit(cold.execute, rename(created, 'Saved', revision=2)).result(timeout=5)
        assert receipt.status == 'applied'
    finally:
        stale.set()


def test_caught_up_changes_validates_a_cold_head_chain(projects, monkeypatch):
    created = create(projects)
    projects.execute(rename(created))
    cold = restarted(projects)
    monkeypatch.setattr(cold, '_schedule_warm', lambda *arguments: None)
    opened = cold.snapshot(created.projectId)  # Head-only fast path.
    ancestor = project_dir(cold, created.projectId) / 'commits' / f'{created.commandId}.json'
    ancestor.write_bytes(ancestor.read_bytes().replace(b'Example', b'Corrupt', 1))
    with pytest.raises(ProjectError, match='缺失或损坏'):
        cold.changes(created.projectId, after=opened.eventCursor)


def test_autosave_racing_the_warm_joins_it_instead_of_replaying_in_parallel(projects, monkeypatch):
    import threading
    created = create(projects)
    for revision in range(1, 25):
        assert projects.execute(rename(created, f'Renamed {revision}', revision)).status == 'applied'
    cold = restarted(projects)
    started, release = threading.Event(), threading.Event()
    replay_after_release = []
    original_history = cold._history

    def blocking_history(path, manifest):
        replay_after_release.append(release.is_set())
        started.set()
        assert release.wait(5)
        return original_history(path, manifest)

    monkeypatch.setattr(cold, '_history', blocking_history)
    session = str(uuid4())
    cold.open(created.projectId, session)
    assert started.wait(5)  # The background validation is in flight and blocked.
    item = dict(id=str(uuid4()), projectId=str(created.projectId), kind='text',
                title='node', position=dict(x=0, y=0), binding=dict(role='empty'))
    with ThreadPoolExecutor(max_workers=1) as executor:
        save = executor.submit(cold.execute, request(created.projectId, 'canvas.show', item=item), session=session)
        assert not save.done()  # It waits for the warm instead of replaying the chain itself.
        release.set()
        assert save.result(timeout=10).status == 'applied'
    # First replay is the warm; the save only replays after it was released and
    # therefore hits the warmed record cache.
    assert replay_after_release == [False, True]


def test_corrupt_ancestor_blocks_writes_but_the_broken_canvas_can_still_be_deleted(projects, monkeypatch, unrecycled):
    # A head-only open serves the canvas, but no write may proceed on a chain
    # that cannot be replayed. Deleting is a lifecycle operation on the broken
    # directory, not a commit on top of it, so it must still be possible.
    created = create(projects)
    projects.execute(rename(created))
    directory = project_dir(projects, created.projectId)
    ancestor = directory / 'commits' / f'{created.commandId}.json'
    ancestor.write_bytes(ancestor.read_bytes().replace(b'Example', b'Corrupt', 1))
    cold = restarted(projects)
    monkeypatch.setattr(cold, '_schedule_warm', lambda *arguments: None)
    assert cold.snapshot(created.projectId).project.name == 'Renamed'
    with pytest.raises(ProjectError) as damaged:
        cold.records(created.projectId)
    assert damaged.value.code == 'storage_unavailable'
    with pytest.raises(ProjectError) as blocked:
        cold.execute(rename(created, 'Saved', revision=2))
    assert blocked.value.code == 'storage_unavailable'
    receipt = cold.execute(trash(created, revision=2))
    assert receipt.status == 'noop'
    assert not directory.exists()
    assert cold.list_projects()['projects'] == []


def test_concurrent_cold_record_parses_keep_cache_byte_accounting(projects, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from opendirector.infrastructure import creation_projects as module

    created = create(projects)
    projects.execute(rename(created))
    cold = restarted(projects)
    path, manifest = cold._read_manifest(created.projectId)
    barrier = threading.Barrier(2)
    original = module.CommitRecord.model_validate_json

    def decode(raw, **kwargs):
        # Force both readers to parse the same record before either caches it.
        barrier.wait(timeout=5)
        return original(raw, **kwargs)

    monkeypatch.setattr(module.CommitRecord, 'model_validate_json', decode)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [executor.submit(cold._record, path, manifest.head) for _ in range(2)]
        for result in results:
            assert result.result(timeout=10).command.commandId == manifest.head
    # The second reader replaces the same entry; the budget must count it once.
    assert len(cold._records_cache) == 1
    assert cold._records_cache_bytes == sum(
        entry[0][2] for entry in cold._records_cache.values())


def test_a_lapsed_lease_has_a_stable_code_and_a_heartbeat_restores_it(projects):
    created = create(projects)
    session = str(uuid4())
    projects.open(created.projectId, session)
    client = uuid4()
    view = {'projectId': str(created.projectId), 'clientId': str(client)}
    with projects.local.transaction() as db:
        db.execute('UPDATE sessions SET expires=0')
    with pytest.raises(ProjectError) as lapsed:
        projects.view(created.projectId, client, view, session=session)
    # The page renews and resends on this code instead of failing every save.
    assert lapsed.value.status == 409 and lapsed.value.code == 'session_expired'
    projects.heartbeat(session, created.projectId)
    projects.view(created.projectId, client, view, session=session)


def count_transactions(store, monkeypatch):
    entered = []
    transaction = store.local.transaction

    def counted():
        entered.append(1)
        return transaction()
    monkeypatch.setattr(store.local, 'transaction', counted)
    return entered


def test_snapshot_if_changed_copies_only_when_the_head_moves(projects, monkeypatch):
    created = create(projects)
    entered = count_transactions(projects, monkeypatch)
    head, first = projects.snapshot_if_changed(created.projectId, None)
    assert head == created.commandId == projects.head(created.projectId)
    assert first == projects.snapshot(created.projectId)
    entered.clear()
    projects.snapshot(created.projectId)
    full = len(entered)
    entered.clear()
    assert projects.snapshot_if_changed(created.projectId, head) == (head, None)
    assert len(entered) == full
    renamed = rename(created)
    projects.execute(renamed)
    entered.clear()
    projects.snapshot(created.projectId)
    full = len(entered)
    entered.clear()
    moved, second = projects.snapshot_if_changed(created.projectId, head)
    assert len(entered) == full
    assert moved == renamed.commandId and second == projects.snapshot(created.projectId)
    assert second.project.name == 'Renamed'
    assert second is not projects.snapshot_if_changed(created.projectId, None)[1]


def test_snapshot_if_changed_finishes_a_pending_publication_like_snapshot(projects):
    """head() skips journal recovery; the gated read must not."""
    created = create(projects)
    command = rename(created)
    fail_at(projects, 'bundle_written')
    with pytest.raises(OSError):
        projects.execute(command)
    assert projects.head(created.projectId) == created.commandId
    projects._checkpoint = lambda stage: None
    head, snapshot = projects.snapshot_if_changed(created.projectId, created.commandId)
    assert head == command.commandId
    assert snapshot.project.name == 'Renamed'
    assert list(projects.intents.glob('*.json')) == []


def test_snapshot_if_changed_rejects_a_rewritten_head_like_snapshot(projects):
    created = create(projects)
    head, _ = projects.snapshot_if_changed(created.projectId, None)
    file = project_dir(projects, created.projectId) / 'commits' / f'{head}.json'
    file.write_bytes(file.read_bytes().replace(b'Example', b'Corrupt'))
    with pytest.raises(ProjectError) as gated:
        projects.snapshot_if_changed(created.projectId, head)
    with pytest.raises(ProjectError) as full:
        projects.snapshot(created.projectId)
    assert gated.value.code == full.value.code == 'storage_unavailable'
    assert str(gated.value) == str(full.value)


def test_rename_keeps_the_lease_and_the_directory_open(projects):
    created = create(projects)
    pid = created.projectId
    folder = projects.root / str(pid)
    session = str(uuid4())
    projects.open(pid, session, persistent=True)
    with (folder / 'keep.txt').open('w') as handle:
        assert projects.execute(rename(created), session=session).status == 'applied'
        handle.write('still open')
    assert (folder / 'keep.txt').read_text() == 'still open'
    assert projects.open(pid, session).project.name == 'Renamed'
    assert restarted(projects).snapshot(pid).project.name == 'Renamed'
    assert projects.editing_state(pid, session) == {'mode': 'edit'}


@pytest.mark.parametrize('source', ['upload', 'agent', 'pipeline', 'conversion'])
def test_trash_refuses_background_activity(projects, source, unrecycled):
    created = create(projects)
    pid = created.projectId
    if source == 'agent':
        projects.register_activity_checker(lambda key: key == pid)
    elif source == 'upload':
        lock = FileLock(projects.state_dir / f'creation-upload-{pid}-{uuid4()}.lock')
        lock.acquire()
    else:
        folder = projects.state_dir / ('pipeline-executions' if source == 'pipeline' else f'video-conversions/{pid}')
        folder.mkdir(parents=True, exist_ok=True)
        task = folder / (f'{pid}-{uuid4()}.json' if source == 'pipeline' else f'{uuid4()}.json')
        task.write_text(json.dumps({'status': 'running'}))
        if source == 'conversion':
            lock = FileLock(task.with_suffix('.lock'))
            lock.acquire()
    try:
        with pytest.raises(ProjectError) as busy:
            projects.execute(trash(created))
        assert busy.value.status == 409
        assert projects.snapshot(pid).project.name == 'Example'
    finally:
        if source in {'upload', 'conversion'}:
            lock.release()
    if source in {'upload', 'conversion'}:
        assert projects.execute(trash(created)).status == 'noop'


def test_trash_refused_by_filesystem_preserves_directory_and_fence(projects, monkeypatch):
    created = create(projects)
    pid = created.projectId
    folder = projects.root / str(pid)

    def refuse(source, target):
        assert source == folder and target.parent == folder.parent
        raise PermissionError('busy')

    monkeypatch.setattr(creation_projects.recycle, 'recyclable', lambda path: False)
    monkeypatch.setattr(creation_projects, 'rename_path', refuse)
    with pytest.raises(ProjectError) as error:
        projects.execute(trash(created))
    assert error.value.code == 'storage_unavailable'
    assert list(projects.root.iterdir()) == [folder]
    assert projects.open(pid, str(uuid4())).project.name == 'Example'


def test_partial_permanent_removal_never_republishes_damaged_project(projects, monkeypatch):
    created = create(projects)

    def fail_after_partial_removal(path, *, recoverable):
        assert not recoverable
        (path / 'project.json').unlink()
        raise OSError('interrupted')

    monkeypatch.setattr(creation_projects.recycle, 'recyclable', lambda path: False)
    monkeypatch.setattr(creation_projects.recycle, 'remove', fail_after_partial_removal)
    with pytest.raises(ProjectError) as error:
        projects.execute(trash(created))
    assert error.value.code == 'storage_unavailable'
    assert not (projects.root / str(created.projectId)).exists()
    assert restarted(projects).list_projects()['projects'] == []
    assert len(list(projects.root.glob('.opendirector-trash-*'))) == 1


def test_os_recycle_restore_returns_a_visible_project(projects, tmp_path, monkeypatch):
    created = create(projects)
    original = projects.root / str(created.projectId)
    recycled = tmp_path / 'mock-bin'

    def move_to_bin(path, *, recoverable):
        assert recoverable and path == original
        path.rename(recycled)

    monkeypatch.setattr(creation_projects.recycle, 'recyclable', lambda path: True)
    monkeypatch.setattr(creation_projects.recycle, 'remove', move_to_bin)
    assert projects.execute(trash(created)).status == 'noop'
    assert not projects.list_projects()['projects']
    recycled.rename(original)
    assert restarted(projects).snapshot(created.projectId).project.name == 'Example'


def test_stream_ownership_survives_another_instance_and_recovers_only_in_partition(projects):
    pid = create(projects).projectId
    owner, other = str(uuid4()), str(uuid4())
    local = projects.local

    def claim(session, partition='browser'):
        return projects.open_canvas(pid, session, allow_preview=True, client_partition=partition)[1]['mode']

    assert claim(owner) == 'edit'
    first = local.attach_stream(owner, pid)
    second = local.attach_stream(owner, pid)
    assert first and second and first != second
    restarted = LocalProjects(local.repository)
    restarted.detach_stream(first)
    restarted.detach_stream(first)
    with local.transaction() as db:
        row = local.editor(db, str(pid))
        assert row['conn_count'] == 1 and row['detached_at'] is None
        assert row['expires'] == float('inf')
    assert claim(other) == 'preview'
    local.detach_stream(second)
    assert claim(other) == 'preview'
    with local.transaction() as db:
        assert local.editor(db, str(pid))['detached_at'] is not None
        db.execute('UPDATE sessions SET detached_at=?', (time.time() - 3,))
    assert claim(other, 'another browser') == 'preview'
    assert claim(other) == 'edit'
    assert projects.editing_state(pid, owner) == {'mode': 'preview'}


def test_restart_reaps_dead_connections_only_and_handles_legacy_sessions(tmp_path):
    local = LocalProjects(tmp_path)
    owner, pid = str(uuid4()), str(uuid4())
    with sqlite3.connect(local.database) as db:
        db.execute('DROP TABLE sessions')
        db.execute('CREATE TABLE sessions(id TEXT PRIMARY KEY, project_id TEXT, expires REAL, path TEXT)')
        db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (owner, pid, float('inf'), 'path'))
    migrated = LocalProjects(tmp_path)
    with migrated.transaction() as db:
        row = migrated.editor(db, pid)
        assert row['detached_at'] is not None and row['client_partition'] == ''
        db.execute('UPDATE sessions SET detached_at=0')
        assert not migrated.acquire_edit_lease(db, dict(id=pid, path='path'), str(uuid4()),
                                               allow_preview=True, client_partition='another browser')
    assert migrated.attach_stream(owner, pid)
    with migrated.transaction() as db:
        db.execute('UPDATE session_streams SET pid=-1')
    restarted = LocalProjects(tmp_path)
    with restarted.transaction() as db:
        row = restarted.editor(db, pid)
        assert row['conn_count'] == 0 and row['detached_at'] is not None
        assert row['expires'] == float('inf')


def test_pid_probe_runs_outside_write_lock_and_cannot_remove_a_new_connection(projects, monkeypatch):
    pid, owner = create(projects).projectId, str(uuid4())
    local = projects.local
    projects.open_canvas(pid, owner, allow_preview=True, client_partition='profile')
    stale = local.attach_stream(owner, pid)
    assert stale

    seen = []

    def probe(process):
        seen.append(process)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(reconnect).result(timeout=2)
        return len(seen) == 2

    def reconnect():
        with local.lease_db_write(timeout=0.5):
            pass
        if len(seen) == 1:
            local.detach_stream(stale)
            assert local.attach_stream(owner, pid)

    monkeypatch.setattr('opendirector.infrastructure.local_projects.pid_alive', probe)
    LocalProjects(local.repository)
    _, state = projects.open_canvas(pid, str(uuid4()), allow_preview=True, client_partition='profile')
    assert state == {'mode': 'preview'}
    with local.transaction() as db:
        assert local.editor(db, str(pid))['conn_count'] == 1
    assert seen == [os.getpid(), os.getpid()]


def test_stream_detach_retries_after_writer_contention_without_removing_a_reconnect(projects, monkeypatch):
    pid, owner = create(projects).projectId, str(uuid4())
    local = projects.local
    projects.open_canvas(pid, owner, allow_preview=True, client_partition='profile')
    first = local.attach_stream(owner, pid)
    second = local.attach_stream(owner, pid)
    assert first and second
    other = LocalProjects(local.repository)
    write = local.lease_db_write
    monkeypatch.setattr(local, 'lease_db_write', lambda: write(timeout=0.05))

    def connections():
        with other.lease_db_read() as db:
            row = other.editor(db, str(pid))
            ids = {r['conn_id'] for r in db.execute('SELECT conn_id FROM session_streams WHERE session_id=?', (owner,))}
            return ids, row['conn_count'], row['detached_at']

    with closing(sqlite3.connect(local.database)) as blocker:
        blocker.execute('BEGIN IMMEDIATE')
        local.detach_stream(first)
        local.detach_stream(first)
        local.detach_stream(second)
        assert connections() == ({first, second}, 2, None)
    live = other.attach_stream(owner, pid)
    assert live
    deadline = time.monotonic() + 5
    while connections()[0] != {live} and time.monotonic() < deadline:
        time.sleep(0.01)
    assert connections() == ({live}, 1, None)
    other.detach_stream(live)
    ids, count, detached = connections()
    assert not ids and count == 0 and detached is not None

"""Recovery, storage and binding changes do not rewrite project history."""
import os
from uuid import uuid4

import pytest

from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.linked_operations import LinkedOperations
from test_linked_registration import delete_asset, linked
from test_linked_reads import published

pytestmark = pytest.mark.cpu


def params(published):
    service, session, asset, _, _ = published
    pid = asset.projectId
    db = service.projects.media_bindings
    command_id = service.projects.linked_command_id(asset)
    return LinkedOperations(db), (pid, asset.id, command_id, 1, uuid4(), session)


def test_moved_original_relink_requires_identical_bytes_and_replays_once(published):
    service, _, asset, source, _ = published
    operations, args = params(published)
    before = service.projects.snapshot(asset.projectId)
    moved = source.rename(source.with_name('moved.png'))
    source.write_bytes(b'x' * moved.stat().st_size)
    with pytest.raises(ProjectError) as error:
        operations.relink(*args, source)
    assert error.value.code == 'content_changed'
    assert operations.bindings.binding(*args[:2]).path == source
    args = (*args[:4], uuid4(), args[-1])
    receipt = operations.relink(*args, moved)
    assert receipt['bindingVersion'] == 2
    assert operations.relink(*args, moved) == receipt
    with pytest.raises(ProjectError) as error:
        operations.relink(*args, source)
    assert error.value.code == 'command_conflict'
    with pytest.raises(ProjectError):
        operations.relink(*args[:4], uuid4(), args[-1], moved)
    assert service.projects.snapshot(asset.projectId) == before
    stream, _ = service.open_media(asset.projectId, asset.id, purpose='display')
    with stream:
        assert stream.read() == moved.read_bytes()


def test_first_relink_can_only_insert_once(published):
    service, _, _, source, _ = published
    operations, args = params(published)
    operations.bindings.forget(*args[:4])
    receipt = operations.relink(*args[:3], None, *args[4:], source)
    assert receipt['bindingVersion'] == 1
    with pytest.raises(ProjectError):
        operations.relink(*args[:3], None, uuid4(), args[-1], source)
    assert service.projects.media_bindings.binding(*args[:2]).binding_version == 1


@pytest.mark.parametrize('interrupted', [True, False])
def test_consolidation_retry_never_needs_original_after_install(published, interrupted, monkeypatch):
    service, session, asset, source, side = published
    operations, args = params(published)
    store = service.projects
    name = parse_command(dict(type='asset.updateMetadata', projectId=asset.projectId, commandId=uuid4(),
        payload=dict(assetId=asset.id, name='new.png'),
        expectedVersions=[dict(objectType='asset', id=asset.id, revision=asset.revision)]))
    assert store.execute(name, session=session).status == 'applied'
    before = store.snapshot(asset.projectId)
    original = source.read_bytes()
    if interrupted:
        def crash(stage):
            if stage == 'linked_installed':
                raise OSError('simulated crash')
        with monkeypatch.context() as patch:
            patch.setattr(store, '_checkpoint', crash)
            with pytest.raises(OSError):
                operations.consolidate(*args)
        source.unlink()
        assert side.exists()
    result = operations.consolidate(*args)
    assert operations.consolidate(*args) == result
    assert result['storage'] == 'managed'
    assert store.snapshot(asset.projectId) == before
    assert not side.exists() and not operations.bindings.binding(*args[:2])
    assert (side.parent / asset.path).read_bytes() == original
    for revision in (1, 2):
        stream, checked = service.open_media(asset.projectId, asset.id, revision=revision)
        with stream:
            assert checked.revision == revision and stream.read() == original


def test_failed_consolidation_does_not_leave_a_temporary_or_drop_link(published, monkeypatch):
    service, _, asset, _, side = published
    operations, args = params(published)
    from opendirector.infrastructure import linked_operations

    def fail(chunks, output, **kwargs):
        output.write(next(chunks))
        raise OSError('simulated disk full')

    monkeypatch.setattr(linked_operations, 'copy_verified_asset', fail)
    with pytest.raises(OSError):
        operations.consolidate(*args)
    assert not list(service.projects.root.glob('.linked-*'))
    assert side.exists() and not (side.parent / asset.path).exists()
    assert operations.bindings.binding(*args[:2])


def test_delete_cleans_only_local_binding_and_never_touches_original(published):
    service, session, asset, source, side = published
    original = source.read_bytes()
    assert delete_asset(service.projects, session, asset).status == 'applied'
    assert not service.projects.media_bindings.binding(asset.projectId, asset.id)
    assert not side.exists() and source.read_bytes() == original


def test_activity_lock_prevents_another_host_deleting_project_after_release(published):
    service, session, asset, _, side = published
    operations, args = params(published)
    store = service.projects
    other = CreationProjects(LocalProjects(store.local.repository))
    pid = asset.projectId
    trash = parse_command(dict(type='project.trash', projectId=pid, commandId=uuid4(), payload={},
        expectedVersions=[dict(objectType='project', id=pid, revision=1)]))
    with operations._active(pid, args[4]):
        store.local.release(session)
        with pytest.raises(ProjectError) as error:
            other.execute(trash)
        assert error.value.code == 'storage_busy'
        assert side.exists()


def test_folder_relink_prefers_relative_match_and_refuses_ambiguous_matches(published, tmp_path):
    _, _, _, source, _ = published
    operations, args = params(published)
    root = tmp_path / 'moved'
    one, two = root / 'first' / source.name, root / 'second' / source.name
    for candidate in (one, two):
        candidate.parent.mkdir(parents=True)
        candidate.write_bytes(source.read_bytes())
    source.unlink()
    with pytest.raises(ProjectError) as error:
        operations.relink(*args, root, folder=True)
    assert error.value.code == 'source_ambiguous'
    assert operations.bindings.binding(*args[:2]).path == source
    result = operations.relink(*args[:4], uuid4(), args[-1], root, folder=True, preferred=two.relative_to(root))
    assert result['bindingVersion'] == 2
    assert operations.bindings.binding(*args[:2]).path == two


def test_linked_folder_grant_cannot_escape_to_another_directory(published, tmp_path):
    _, _, _, source, _ = published
    operations, args = params(published)
    root = tmp_path / 'folder'
    root.mkdir()
    with pytest.raises(ProjectError):
        operations.relink(*args, root, folder=True, preferred=source)
    assert operations.bindings.binding(*args[:2]).binding_version == 1


def test_rename_during_consolidation_installs_into_current_project(published, monkeypatch):
    from opendirector.infrastructure import linked_operations

    service, session, asset, source, side = published
    operations, args = params(published)
    original = linked_operations.copy_verified_asset
    pid = asset.projectId

    def rename_during_copy(*args, **kwargs):
        assert not service.projects._publication_lock(pid).is_locked
        original(*args, **kwargs)
        rename = parse_command(dict(projectId=pid, commandId=uuid4(), type='project.rename',
            payload=dict(name='Moved'), expectedVersions=[dict(objectType='project', id=pid, revision=1)]))
        assert service.projects.execute(rename, session=session).status == 'applied'

    monkeypatch.setattr(linked_operations, 'copy_verified_asset', rename_during_copy)
    assert operations.consolidate(*args)['storage'] == 'managed'
    current, _ = service.projects._published_manifest(pid)
    assert current == side.parent == service.projects.root / str(pid)
    assert service.projects.snapshot(pid).project.name == 'Moved'
    assert (current / asset.path).read_bytes() == source.read_bytes()
    assert not (current / side.name).exists()


def test_slow_binding_status_does_not_block_event_loop(published, monkeypatch):
    import asyncio
    from threading import get_ident
    from opendirector.application.library.linked_imports import LinkedImports, LinkedRequest
    service, session, asset, _, _ = published
    imports = LinkedImports(service.projects, lambda pid: None)
    owner = get_ident()
    def status(pid):
        assert get_ident() != owner
        return []
    monkeypatch.setattr(imports.bindings, 'status', status)
    try:
        response = asyncio.run(imports.request(asset.projectId, session, LinkedRequest(action='status')))
        assert response == dict(links=[], tasks=[])
    finally:
        imports.close()


@pytest.mark.parametrize('rewrite', [False, True])
def test_consolidation_does_not_trust_replaced_staging_path(published, monkeypatch, tmp_path, rewrite):
    service, _, asset, source, side = published
    operations, args = params(published)
    replacement = tmp_path / 'replacement'
    replacement.write_bytes(b'x' * source.stat().st_size)
    install = operations._install_verified

    def swap(temporary, target, output, signature):
        if rewrite:
            temporary.write_bytes(replacement.read_bytes())
            os.utime(temporary, ns=(signature.st_atime_ns, signature.st_mtime_ns))
        else:
            replacement.replace(temporary)
        install(temporary, target, output, signature)

    with monkeypatch.context() as patch:
        patch.setattr(operations, '_install_verified', swap)
        with pytest.raises(PermissionError if os.name == 'nt' else ProjectError) as error:
            operations.consolidate(*args)
        if os.name != 'nt':
            assert error.value.code == 'command_conflict'
        else:
            assert not list(service.projects.root.glob('.linked-*'))
    assert side.exists() and not (side.parent / asset.path).exists()
    assert operations.bindings.binding(*args[:2])
    stream, _ = service.open_media(asset.projectId, asset.id, purpose='display')
    with stream:
        assert stream.read() == source.read_bytes()
    assert operations.consolidate(*args)['storage'] == 'managed'
    assert (side.parent / asset.path).read_bytes() == source.read_bytes()


def test_consolidation_never_overwrites_concurrent_destination(published, monkeypatch):
    _, _, asset, source, side = published
    operations, args = params(published)
    install = operations._install_verified

    def race(temporary, target, output, signature):
        target.write_bytes(b'other content')
        install(temporary, target, output, signature)

    monkeypatch.setattr(operations, '_install_verified', race)
    with pytest.raises((ProjectError, FileExistsError)):
        operations.consolidate(*args)
    assert (side.parent / asset.path).read_bytes() == b'other content'
    assert side.exists() and source.exists()


def test_relink_folder_missing_root_raises_project_error(published, tmp_path):
    operations, args = params(published)
    with pytest.raises(ProjectError) as error:
        operations.relink(*args, tmp_path / 'missing-dir', folder=True)
    assert error.value.code == 'source_unauthorized'


def test_linked_changes_submit_after_close_raises_session_expired(published):
    from opendirector.application.library.linked_changes import LinkedChanges, StorageChange

    service, session, asset, _, _ = published
    command_id = service.projects.linked_command_id(asset)
    changes = LinkedChanges(service.projects)
    changes.release(None)
    with pytest.raises(ProjectError) as error:
        changes.submit(asset.projectId, session, StorageChange(asset.id, command_id, 1, uuid4()))
    assert error.value.code == 'session_expired'


def test_operation_receipt_queryable_after_new_session_and_host_restart(published, tmp_path):
    from time import monotonic, sleep
    from fastapi.testclient import TestClient
    from opendirector.application.library.linked_changes import LinkedChanges, StorageChange
    from opendirector.infrastructure.linked_bindings import MediaBindings
    from opendirector_api.main import create_app

    service, session, asset, _, side = published
    store = service.projects
    pid = asset.projectId
    command_id = store.linked_command_id(asset)
    op_id = uuid4()
    changes = LinkedChanges(store)
    try:
        changes.submit(pid, session, StorageChange(asset.id, command_id, 1, op_id))
        deadline = monotonic() + 5
        while changes.status(pid, session, op_id)['status'] in ('queued', 'running') and monotonic() < deadline:
            sleep(.01)
        committed = changes.status(pid, session, op_id)
        assert committed['status'] == 'succeeded'
        assert committed['receipt']['storage'] == 'managed'
        assert not side.exists()
    finally:
        changes.close()

    fresh_session = str(uuid4())
    profile = tmp_path / 'profile'
    restarted = CreationProjects(LocalProjects(store.local.repository))
    restarted.media_bindings = MediaBindings(restarted, profile)
    restarted_changes = LinkedChanges(restarted)
    try:
        found = restarted_changes.status(pid, fresh_session, op_id)
        assert found['status'] == 'succeeded'
        assert found['receipt'] == committed['receipt']
        assert found['assetId'] == asset.id

        unknown_op = uuid4()
        with restarted.media_bindings._db(write=True) as db:
            db.execute(
                'INSERT INTO linked_media_operations VALUES (?,?,?,?,NULL)',
                (restarted.media_bindings.repository, str(pid), str(unknown_op), 'digest'),
            )
        unknown = restarted_changes.status(pid, fresh_session, unknown_op)
        assert unknown['status'] == 'unknown' and unknown['receipt'] is None
        with pytest.raises(ProjectError) as missing:
            restarted_changes.status(pid, fresh_session, uuid4())
        assert missing.value.code == 'missing_object'
    finally:
        restarted_changes.close()

    app = create_app(store.local, desktop_media=(profile, 'b' * 64))
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': fresh_session}
    with TestClient(app, headers=headers) as client:
        base = f'/api/creation/projects/{pid}/linked-media'
        via_get = client.get(f'{base}/operations/{op_id}')
        assert via_get.status_code == 200, via_get.text
        assert via_get.json()['status'] == 'succeeded'
        assert via_get.json()['receipt'] == committed['receipt']
        via_action = client.post(f'{base}/actions', json={'action': 'operation', 'operationId': str(op_id)})
        assert via_action.status_code == 200, via_action.text
        assert via_action.json()['status'] == 'succeeded'
        assert via_action.json()['receipt'] == committed['receipt']


def test_consolidation_recovery_rejects_same_size_rewrite_with_restored_mtime(published, monkeypatch):
    from types import SimpleNamespace

    service, _, asset, source, side = published
    operations, args = params(published)
    store = service.projects
    original = source.read_bytes()

    def crash(stage):
        if stage == 'linked_installed':
            raise OSError('simulated crash')

    with monkeypatch.context() as patch:
        patch.setattr(store, '_checkpoint', crash)
        with pytest.raises(OSError):
            operations.consolidate(*args)

    target = side.parent / asset.path
    assert target.read_bytes() == original and side.exists()
    source.unlink()

    current = target.lstat()
    changed_ctime = SimpleNamespace(
        st_dev=current.st_dev, st_ino=current.st_ino, st_size=current.st_size,
        st_mtime_ns=current.st_mtime_ns, st_ctime_ns=current.st_ctime_ns + 1,
    )
    with monkeypatch.context() as patch:
        patch.setattr(os, 'name', 'posix')
        assert not operations._same_signature(
            target,
            (changed_ctime.st_dev, changed_ctime.st_ino, changed_ctime.st_size,
             changed_ctime.st_mtime_ns, changed_ctime.st_ctime_ns),
        )

    calls = 0
    original_lock = store._publication_lock
    if os.name == 'nt':
        blocked = []

        def try_tamper(project_id):
            nonlocal calls
            calls += 1
            if calls == 2:
                before = target.stat()
                try:
                    target.write_bytes(b'!' * before.st_size)
                except PermissionError:
                    blocked.append(True)
            return original_lock(project_id)

        with monkeypatch.context() as patch:
            patch.setattr(store, '_publication_lock', try_tamper)
            receipt = operations.consolidate(*args)
        assert blocked == [True]
        assert receipt['storage'] == 'managed'
        assert target.read_bytes() == original
        return

    tampered = b'!' * len(original)

    def tamper_before_lock(project_id):
        nonlocal calls
        calls += 1
        if calls == 2:
            before = target.stat()
            target.write_bytes(tampered)
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        return original_lock(project_id)

    with monkeypatch.context() as patch:
        patch.setattr(store, '_publication_lock', tamper_before_lock)
        with pytest.raises(ProjectError) as error:
            operations.consolidate(*args)
    assert error.value.code == 'command_conflict'
    assert side.exists()
    assert operations.bindings.binding(*args[:2]) is not None
    assert target.read_bytes() == tampered
    with operations.bindings._db() as db:
        row = db.execute(
            'SELECT receipt FROM linked_media_operations WHERE repository_key=? AND project_id=? AND operation_id=?',
            (operations.bindings.repository, str(args[0]), str(args[4])),
        ).fetchone()
    assert row is not None and row['receipt'] is None


def test_consolidation_cleanup_preserves_replaced_staging_file(published, monkeypatch, tmp_path):
    service, _, asset, source, side = published
    operations, args = params(published)
    from opendirector.infrastructure import linked_operations

    decoy = tmp_path / 'decoy-file'
    decoy.write_bytes(b'must survive')
    real_copy = linked_operations.copy_verified_asset
    blocked = []
    replaced = []

    def swap_and_fail(chunks, output, **kwargs):
        real_copy(chunks, output, **kwargs)
        pattern = '.linked-*' if os.name == 'nt' else '.linked-*/content'
        found = list(service.projects.root.glob(pattern))
        target_staging = next((item for item in found if item.is_file()), None)
        assert target_staging is not None
        if os.name == 'nt':
            try:
                os.replace(decoy, target_staging)
            except PermissionError:
                blocked.append(True)
        else:
            assert target_staging.parent.stat().st_mode & 0o077 == 0
            replaced.append(target_staging)
        raise OSError('simulated post-copy failure')

    monkeypatch.setattr(linked_operations, 'copy_verified_asset', swap_and_fail)
    with pytest.raises(OSError):
        operations.consolidate(*args)
    if os.name == 'nt':
        assert blocked == [True]
    else:
        assert replaced and not replaced[0].exists()
    assert not list(service.projects.root.glob('.linked-*'))
    assert decoy.read_bytes() == b'must survive'
    assert side.exists() and not (side.parent / asset.path).exists()
    assert source.exists()


def test_relink_rejects_candidate_changed_before_publication_lock(published, monkeypatch):
    service, _, asset, source, _ = published
    operations, args = params(published)
    moved = source.with_name('moved-relink.png')
    moved.write_bytes(source.read_bytes())
    original_lock = service.projects._publication_lock
    calls = 0

    if os.name == 'nt':
        blocked = []

        def tamper_or_mismatch(project_id):
            nonlocal calls
            calls += 1
            if calls == 2:
                try:
                    moved.write_bytes(b'!' * moved.stat().st_size)
                except PermissionError:
                    blocked.append(True)
            return original_lock(project_id)

        with monkeypatch.context() as patch:
            patch.setattr(service.projects, '_publication_lock', tamper_or_mismatch)
            receipt = operations.relink(*args, moved)
        assert blocked == [True]
        assert receipt['bindingVersion'] == 2
        assert operations.bindings.binding(*args[:2]).path == moved

        second_op = (*args[:3], 2, uuid4(), args[-1])
        calls = 0
        with monkeypatch.context() as patch:
            patch.setattr(operations, '_same_signature', lambda *a, **kw: False)
            with pytest.raises(ProjectError) as error:
                operations.relink(*second_op, moved)
        assert error.value.code == 'content_changed'
        assert operations.bindings.binding(*args[:2]).binding_version == 2
        return

    def tamper_before_lock(project_id):
        nonlocal calls
        calls += 1
        if calls == 2:
            before = moved.stat()
            moved.write_bytes(b'!' * before.st_size)
            os.utime(moved, ns=(before.st_atime_ns, before.st_mtime_ns))
        return original_lock(project_id)

    with monkeypatch.context() as patch:
        patch.setattr(service.projects, '_publication_lock', tamper_before_lock)
        with pytest.raises(ProjectError) as error:
            operations.relink(*args, moved)
    assert error.value.code == 'content_changed'
    assert operations.bindings.binding(*args[:2]).path == source
    assert operations.bindings.binding(*args[:2]).binding_version == 1
    with operations.bindings._db() as db:
        row = db.execute(
            'SELECT receipt FROM linked_media_operations WHERE repository_key=? AND project_id=? AND operation_id=?',
            (operations.bindings.repository, str(args[0]), str(args[4])),
        ).fetchone()
    assert row is not None and row['receipt'] is None

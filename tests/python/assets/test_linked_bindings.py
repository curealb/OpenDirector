"""Desktop-only access and recovery of verified original media."""
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.creation_uploads import upload_asset_id
from opendirector.infrastructure.linked_bindings import MediaBindings, open_original
from opendirector.infrastructure.local_projects import LocalProjects
from test_linked_registration import linked, delete_asset
from opendirector.domain.creation.commands import parse_command

pytestmark = pytest.mark.cpu


def test_activated_binding_is_machine_local_and_repository_scoped(linked, tmp_path):
    store, session, cmd, record, side = linked
    profile = tmp_path / 'profile'
    source = tmp_path / 'frame.png'
    db = MediaBindings(store, profile)
    aid = upload_asset_id(cmd.projectId, cmd.payload.uploadHandle)
    with db.registration(cmd, record, source):
        assert db.binding(cmd.projectId, aid) is None
        receipt = CreationAssets(store).register_linked(cmd, record, session=session)
        assert receipt.status == 'applied'
        assert db.binding(cmd.projectId, aid) is None
        assert db.activate(cmd.projectId, cmd.commandId)
    binding = db.binding(cmd.projectId, aid)
    assert binding.path == source and binding.command_id == cmd.commandId
    assert binding.binding_version == 1 and binding.grant_ref is None
    assert (profile / 'linked-media.sqlite3').is_file()
    assert not list(store.local.repository.rglob('linked-media.sqlite3'))
    for path in [side, *side.parent.glob('commits/*.json')]:
        assert json.dumps(str(source)) not in path.read_text(encoding='utf-8')
    other = CreationProjects(LocalProjects(tmp_path / 'other'))
    assert MediaBindings(other, profile).binding(cmd.projectId, aid) is None
    assert MediaBindings(store, tmp_path / 'other-profile').binding(cmd.projectId, aid) is None
    assert MediaBindings(store, profile).binding(cmd.projectId, aid) == binding


@pytest.mark.parametrize('state', ['unpublished', 'inflight', 'committed', 'deleted', 'managed', 'missing'])
def test_recovery_only_activates_current_published_link(linked, tmp_path, state):
    store, session, cmd, record, side = linked
    source = tmp_path / 'frame.png'
    profile = tmp_path / 'profile'
    db = MediaBindings(store, profile)
    pid = cmd.projectId
    aid = upload_asset_id(pid, cmd.payload.uploadHandle)
    with db.registration(cmd, record, source):
        if state != 'unpublished':
            assert CreationAssets(store).register_linked(cmd, record, session=session).status == 'applied'
        if state == 'inflight':
            MediaBindings(store, profile).recover()
            assert db.binding(pid, aid) is None
        if state == 'deleted':
            assert delete_asset(store, session, store.snapshot(pid).assets[0]).status == 'applied'
        if state == 'managed':
            target = side.parent / 'assets' / str(aid)
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(source.read_bytes())
        if state == 'missing':
            source.rename(source.with_name('moved.png'))
    before = side.read_bytes() if side.exists() else None
    snapshot = store.snapshot(pid)
    store.local.release(session)
    restored = CreationProjects(LocalProjects(store.local.repository))
    recovery = MediaBindings(restored, profile)
    recovery.recover()
    assert restored.snapshot(pid) == snapshot
    assert (side.read_bytes() if side.exists() else None) == before
    assert bool(recovery.binding(pid, aid)) == (state in ('inflight', 'committed'))
    if state == 'missing':
        source.with_name('moved.png').rename(source)
        recovery.recover()
        assert recovery.binding(pid, aid).path == source


def test_mismatched_preparation_cannot_overwrite_verified_identity(linked, tmp_path):
    store, _, cmd, record, _ = linked
    bindings = MediaBindings(store, tmp_path / 'profile')
    source = tmp_path / 'frame.png'
    with bindings.registration(cmd, record, source):
        pass
    changed = record.model_copy(update={'fingerprint': 'sha256:' + 'a' * 64})
    with pytest.raises(ProjectError) as error:
        with bindings.registration(cmd, changed, source):
            pytest.fail('accepted changed content')
    assert error.value.code == 'command_conflict'


def test_external_open_only_reads_regular_files_without_links(tmp_path):
    directory = tmp_path / 'original'
    directory.mkdir()
    source = directory / 'test.mp4'
    source.write_bytes(b'abc')
    with open_original(source) as stream:
        assert stream.read() == b'abc' and not stream.writable()
    link = tmp_path / 'alias'
    if sys.platform == 'win32':
        subprocess.run(['cmd.exe', '/c', 'mklink', '/J', str(link), str(directory)], check=True)
    else:
        link.symlink_to(directory, target_is_directory=True)
    for bad in [directory, link / source.name, Path('relative.mp4'), directory / '..' / directory.name / source.name]:
        with pytest.raises(ProjectError):
            with open_original(bad):
                pytest.fail('accepted out-of-scope input')
    assert source.read_bytes() == b'abc'


def test_trash_preserves_receipt_after_local_cleanup_failure(linked, tmp_path, monkeypatch, caplog):
    store, session, cmd, _, side = linked
    store.media_bindings = MediaBindings(store, tmp_path / 'profile')
    def fail(pid):
        raise ProjectError('busy', 409, code='storage_unavailable')
    monkeypatch.setattr(store.media_bindings, 'forget_project', fail)
    monkeypatch.setattr(CreationProjects, 'delete_mode', 'permanent')
    store.local.release(session)
    receipt = store.execute(parse_command(dict(type='project.trash', projectId=cmd.projectId,
        commandId=uuid4(), payload={}, expectedVersions=[dict(objectType='project', id=cmd.projectId, revision=1)])))
    assert receipt.status == 'noop' and not side.parent.exists()
    assert str(cmd.projectId) in caplog.text


def test_failed_verification_remains_visible_until_retry(linked, tmp_path, monkeypatch):
    from opendirector.infrastructure import linked_bindings
    store, session, cmd, record, _ = linked
    db = MediaBindings(store, tmp_path / 'profile')
    with db.registration(cmd, record, tmp_path / 'frame.png'):
        CreationAssets(store).register_linked(cmd, record, session=session)
        assert db.activate(cmd.projectId, cmd.commandId)
    asset = store.snapshot(cmd.projectId).assets[0]
    calls = []
    def fail(*args, **kwargs):
        calls.append(1)
        raise OSError('read failed')
    with monkeypatch.context() as patch:
        patch.setattr(linked_bindings, 'stream_identity', fail)
        with pytest.raises(ProjectError) as pending:
            db.require_ready(asset, cmd.commandId)
        assert pending.value.code == 'media_verifying'
        db.verifiers.submit(lambda: None).result()
        import time
        deadline = time.monotonic() + 5
        while db.status(cmd.projectId)[0]['status'] == 'verifying' and time.monotonic() < deadline:
            time.sleep(0.01)
        assert db.status(cmd.projectId)[0]['errorCode'] == 'storage_unavailable'
        with pytest.raises(ProjectError) as failed:
            db.require_ready(asset, cmd.commandId)
        assert failed.value.code == 'storage_unavailable' and calls == [1]
        with pytest.raises(ProjectError) as display:
            db.open_media(asset, cmd.commandId, purpose='display')
        assert display.value.code == 'storage_unavailable' and calls == [1]
    with db.open_media(asset, cmd.commandId, purpose='retry'):
        pass
    assert db.status(cmd.projectId)[0]['status'] == 'online'


def test_cleanup_unreadable_preserves_result_when_binding_scan_fails(linked, tmp_path, monkeypatch, caplog):
    store, session, cmd, _, side = linked
    store.local.release(session)
    store.media_bindings = MediaBindings(store, tmp_path / 'profile')
    monkeypatch.setattr(CreationProjects, 'delete_mode', 'permanent')
    next((side.parent / 'commits').glob('*.json')).write_text('{broken')
    scan = store._scan

    def unavailable():
        if not side.parent.exists():
            raise PermissionError('scan failed')
        return scan()

    monkeypatch.setattr(store, '_scan', unavailable)
    monkeypatch.setattr(store.media_bindings, 'forget_project', lambda pid: pytest.fail('uncertain ownership'))
    result = store.cleanup_unreadable()
    assert len(result['removed']) == 1 and not result['failed']
    assert not side.parent.exists() and str(cmd.projectId) in caplog.text


def test_render_open_verifies_original_content(linked, tmp_path, monkeypatch):
    store, session, cmd, record, _ = linked
    source = tmp_path / 'frame.png'
    original = source.read_bytes()
    db = MediaBindings(store, tmp_path / 'profile')
    with db.registration(cmd, record, source):
        CreationAssets(store).register_linked(cmd, record, session=session)
        assert db.activate(cmd.projectId, cmd.commandId)
    asset = store.snapshot(cmd.projectId).assets[0]
    with monkeypatch.context() as patch:
        patch.setattr(MediaBindings, '_is_pinned_drive', staticmethod(lambda path: False))
        with pytest.raises(ProjectError) as unpinned:
            db.open_media(asset, cmd.commandId, purpose='render')
        assert unpinned.value.code == 'render_unpinned'
    if sys.platform != 'win32':
        monkeypatch.setattr(MediaBindings, '_is_pinned_drive', staticmethod(lambda path: True))
    with db.open_media(asset, cmd.commandId, purpose='render') as stream:
        assert stream.read() == original
    modified = original[:-1] + bytes([original[-1] ^ 1])
    assert len(modified) == len(original)
    source.write_bytes(modified)
    for _ in range(2):
        with pytest.raises(ProjectError) as changed:
            db.open_media(asset, cmd.commandId, purpose='render')
        assert changed.value.code == 'content_changed'
    assert db.status(cmd.projectId)[0]['status'] == 'content_changed'
    source.write_bytes(original)
    with db.open_media(asset, cmd.commandId, purpose='render') as stream:
        assert stream.read() == original


def test_require_ready_verifies_content_without_inode(linked, tmp_path, monkeypatch):
    from opendirector.infrastructure import linked_bindings
    store, session, cmd, record, _ = linked
    source = tmp_path / 'frame.png'
    original = source.read_bytes()
    db = MediaBindings(store, tmp_path / 'profile')
    with db.registration(cmd, record, source):
        CreationAssets(store).register_linked(cmd, record, session=session)
        assert db.activate(cmd.projectId, cmd.commandId)
    asset = store.snapshot(cmd.projectId).assets[0]
    real_signature = linked_bindings.file_signature

    def no_inode(stream):
        sig = real_signature(stream)
        return (sig[0], 0, *sig[2:])

    monkeypatch.setattr(linked_bindings, 'file_signature', no_inode)
    assert db.require_ready(asset, cmd.commandId) is None
    assert db.status(cmd.projectId)[0]['status'] == 'unverified'
    modified = original[:-1] + bytes([original[-1] ^ 1])
    assert len(modified) == len(original)
    source.write_bytes(modified)
    with pytest.raises(ProjectError) as changed:
        db.require_ready(asset, cmd.commandId)
    assert changed.value.code == 'content_changed'
    stat = source.stat()
    source.write_bytes(original)
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert db.require_ready(asset, cmd.commandId) is None


def test_probe_accepts_string_path(linked, tmp_path):
    source = tmp_path / 'frame.png'
    assert MediaBindings.probe(str(source), expected_kind='image') == MediaBindings.probe(source, expected_kind='image')


def test_render_open_retries_transient_verification_failure(linked, tmp_path, monkeypatch):
    from opendirector.infrastructure import linked_bindings
    store, session, cmd, record, _ = linked
    source = tmp_path / 'frame.png'
    original = source.read_bytes()
    db = MediaBindings(store, tmp_path / 'profile')
    with db.registration(cmd, record, source):
        CreationAssets(store).register_linked(cmd, record, session=session)
        assert db.activate(cmd.projectId, cmd.commandId)
    asset = store.snapshot(cmd.projectId).assets[0]
    if sys.platform != 'win32':
        monkeypatch.setattr(MediaBindings, '_is_pinned_drive', staticmethod(lambda path: True))

    def fail(*args, **kwargs):
        raise OSError('transient read error')

    with monkeypatch.context() as patch:
        patch.setattr(linked_bindings, 'stream_identity', fail)
        with pytest.raises(ProjectError) as error:
            db.open_media(asset, cmd.commandId, purpose='render')
        assert error.value.code == 'storage_unavailable'
    assert db.status(cmd.projectId)[0]['errorCode'] == 'storage_unavailable'
    with db.open_media(asset, cmd.commandId, purpose='render') as stream:
        assert stream.read() == original
    status = db.status(cmd.projectId)[0]
    assert status['status'] == 'online' and 'errorCode' not in status

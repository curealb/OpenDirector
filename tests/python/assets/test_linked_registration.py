"""Project storage contract for verified, externally held media."""
from hashlib import sha256
import json
from uuid import uuid4

from PIL import Image
import pytest

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.creation_uploads import UploadRecord, inspect_file, upload_asset_id
from opendirector.infrastructure.local_projects import LocalProjects
from project_paths import project_dir

pytestmark = pytest.mark.cpu
DEEPLY_NESTED_JSON = b'[' * 10000 + b']' * 10000


def command(pid, kind, **payload):
    return parse_command(dict(projectId=pid, commandId=uuid4(), type=kind, payload=payload))


@pytest.fixture
def linked(tmp_path):
    store = CreationProjects(LocalProjects(tmp_path / 'repository'))
    pid, session = uuid4(), str(uuid4())
    store.execute(command(pid, 'project.create', name='External'))
    store.open(pid, session)
    file = tmp_path / 'frame.png'
    Image.new('RGB', (8, 6), 'blue').save(file)
    kind, metadata = inspect_file(file, file.name)
    record = UploadRecord(kind=kind, metadata=metadata, fingerprint='sha256:' + sha256(file.read_bytes()).hexdigest())
    cmd = command(pid, 'asset.import', uploadHandle=uuid4(), expectedKind=kind, name=file.name)
    return store, session, cmd, record, project_dir(store, pid) / 'linked-assets.json'


def test_linked_import_preserves_v2_and_public_registration_requires_staging(linked, monkeypatch):
    store, session, cmd, record, side = linked
    pid = cmd.projectId
    service = CreationAssets(store)
    aid = upload_asset_id(pid, cmd.payload.uploadHandle)
    with pytest.raises(ProjectError):
        store.execute(cmd, session=session)
    with pytest.raises(ProjectError):
        service.register_linked(cmd, record, session=str(uuid4()))
    assert not side.exists()
    receipt = service.register_linked(cmd, record, session=session)
    assert receipt.status == 'applied'
    snapshot = store.snapshot(pid)
    asset, = snapshot.assets
    assert asset.id == aid and asset.path == f'assets/{aid}'
    assert asset.metadata == record.metadata and asset.fingerprint == record.fingerprint
    assert asset.provenance.source == 'upload' and asset.revision == 1
    assert not (side.parent / asset.path).exists()
    assert json.loads(side.read_bytes()) == dict(schemaVersion=1, projectId=str(pid), assets={
        str(aid): dict(commandId=str(cmd.commandId), fingerprint=record.fingerprint)})
    assert store.linked_command_id(asset) == cmd.commandId
    with monkeypatch.context() as m:
        m.setattr(store, '_history', lambda *_: pytest.fail('repeated history scan'))
        assert store.linked_command_id(asset) == cmd.commandId
    side.unlink()
    assert store.linked_command_id(asset) is None
    assert service.register_linked(cmd, record, session=session) == receipt
    assert not side.exists()


def test_noop_rejection_and_conflict_preserve_existing_link(linked):
    store, session, cmd, record, side = linked
    service = CreationAssets(store)
    original = service.register_linked(cmd, record, session=session)
    before = side.read_bytes()
    duplicate = cmd.model_copy(update={'commandId': uuid4()})
    assert service.register_linked(duplicate, record, session=session).status == 'noop'
    mismatch = record.model_copy(update={'fingerprint': 'sha256:' + '0' * 64})
    other = cmd.model_copy(update={'commandId': uuid4()})
    assert service.register_linked(other, mismatch, session=session).status == 'rejected'
    conflict = cmd.model_copy(update={'payload': cmd.payload.model_copy(update={'name': 'elsewhere.png'})})
    with pytest.raises(ProjectError) as error:
        service.register_linked(conflict, record, session=session)
    assert error.value.code == 'command_conflict'
    assert service.register_linked(cmd, record, session=session) == original
    assert side.read_bytes() == before
    assert store.linked_command_id(store.snapshot(cmd.projectId).assets[0]) == cmd.commandId


@pytest.mark.parametrize('corrupt', [b'', b'{', b'{}', b'{"schemaVersion":2,"assets":{}}',
                                     pytest.param(DEEPLY_NESTED_JSON, id='deeply-nested'),
                                     pytest.param(
                                         json.dumps(dict(schemaVersion=1, projectId='00000000-0000-4000-8000-000000000001', assets={})).encode(),
                                         id='mismatched-project-id',
                                     )])
def test_damaged_sidecar_stays_untouched(linked, corrupt):
    store, session, cmd, record, side = linked
    side.write_bytes(corrupt)
    with pytest.raises(ProjectError) as error:
        CreationAssets(store).register_linked(cmd, record, session=session)
    assert error.value.code == 'storage_unavailable'
    assert side.read_bytes() == corrupt and not store.snapshot(cmd.projectId).assets


@pytest.mark.parametrize('duplicate', ['assets', 'asset_id', 'command_id'])
def test_duplicate_sidecar_keys_block_registration_without_losing_links(linked, duplicate):
    store, session, cmd, record, side = linked
    service = CreationAssets(store)
    assert service.register_linked(cmd, record, session=session).status == 'applied'
    before = store.snapshot(cmd.projectId)
    manifest = side.parent / 'project.json'
    original = manifest.read_bytes()
    asset, = before.assets
    data = json.dumps(json.loads(side.read_bytes()))
    if duplicate == 'assets':
        data = data[:-1] + ',"assets":{}}'
    elif duplicate == 'asset_id':
        data = data.replace(f'"{asset.id}":', f'"{asset.id}":null,"{asset.id}":')
    else:
        data = data.replace('"commandId":', '"commandId":null,"commandId":')
    side.write_bytes(data.encode())

    other = command(cmd.projectId, 'asset.import', uploadHandle=uuid4(), name='other.png', expectedKind='image')
    with pytest.raises(ProjectError) as error:
        service.register_linked(other, record, session=session)
    assert error.value.code == 'storage_unavailable'
    assert side.read_bytes() == data.encode()
    assert manifest.read_bytes() == original
    assert store.snapshot(cmd.projectId) == before


@pytest.mark.parametrize('stage', ['before_intent', 'journaled', 'bundle_written', 'published', 'finished'])
def test_linked_interrupted_import_uses_original_journal(linked, stage, monkeypatch):
    store, session, cmd, record, side = linked
    pid = cmd.projectId

    def crash(at):
        if at == stage:
            assert side.is_file()
            raise OSError('interrupted')

    if stage == 'before_intent':
        monkeypatch.setattr(store, '_write_intent', lambda _: crash(stage))
    else:
        store._checkpoint = crash
    with pytest.raises(OSError, match='interrupted'):
        CreationAssets(store).register_linked(cmd, record, session=session)
    restored = CreationProjects(LocalProjects(store.local.repository))
    if stage == 'before_intent':
        assert not restored.snapshot(pid).assets
        assert side.exists()
        new_cmd = command(pid, 'asset.import', uploadHandle=uuid4(), name='other.png', expectedKind='image')
        CreationAssets(restored).register_linked(new_cmd, record, session=session)
        assert list(json.loads(side.read_text())['assets']) == [str(upload_asset_id(pid, new_cmd.payload.uploadHandle))]
        return
    asset, = restored.snapshot(pid).assets
    assert restored.receipt(pid, cmd.commandId).status == 'applied'
    assert restored.linked_command_id(asset) == cmd.commandId
    assert not (side.parent / asset.path).exists()


def delete_asset(store, session, asset):
    from opendirector.application.creation.creation_history import CreationHistory

    preview = CreationHistory(store).delete_preview(asset.projectId, [asset.id], True)
    assert preview['canDelete']
    remove = parse_command(dict(type='asset.delete', commandId=uuid4(), projectId=asset.projectId,
        expectedVersions=[dict(objectType='asset', id=asset.id, revision=asset.revision)],
        expectedPreview=preview['fingerprint'], payload=dict(assetIds=[asset.id], clearHistory=True)))
    return store.execute(remove, session=session)


def test_deeply_nested_sidecar_cannot_hide_published_delete_receipt(linked):
    store, session, cmd, record, side = linked
    CreationAssets(store).register_linked(cmd, record, session=session)
    asset, = store.snapshot(cmd.projectId).assets
    side.write_bytes(DEEPLY_NESTED_JSON)
    receipt = delete_asset(store, session, asset)
    assert receipt.status == 'applied'
    assert store.receipt(cmd.projectId, receipt.commandId) == receipt
    assert not store.snapshot(cmd.projectId).assets
    assert side.read_bytes() == DEEPLY_NESTED_JSON


def test_busy_lease_db_during_sidecar_cleanup_preserves_delete_receipt(linked, monkeypatch):
    store, session, cmd, record, side = linked
    CreationAssets(store).register_linked(cmd, record, session=session)
    asset, = store.snapshot(cmd.projectId).assets
    original = side.read_bytes()
    blocker = store.local._connect_db(readonly=False, timeout=1)

    def hold_writer(stage):
        if stage == 'finished':
            blocker.execute('BEGIN IMMEDIATE')

    monkeypatch.setattr(store, '_checkpoint', hold_writer)
    try:
        receipt = delete_asset(store, session, asset)
        assert blocker.in_transaction
    finally:
        blocker.close()
    assert receipt.status == 'applied'
    assert store.receipt(cmd.projectId, receipt.commandId) == receipt
    assert not store.snapshot(cmd.projectId).assets
    assert side.read_bytes() == original and store.linked_command_id(asset) is None


def test_delete_only_removes_matching_link_and_old_declarations_cannot_revive(linked):
    store, session, cmd, record, side = linked
    service = CreationAssets(store)
    service.register_linked(cmd, record, session=session)
    pid = cmd.projectId
    other = command(pid, 'asset.import', uploadHandle=uuid4(), name='other.png', expectedKind='image')
    service.register_linked(other, record, session=session)
    first, second = store.snapshot(pid).assets
    previous = side.read_bytes()
    assert delete_asset(store, session, first).status == 'applied'
    assert list(json.loads(side.read_bytes())['assets']) == [str(second.id)]
    assert delete_asset(store, session, second).status == 'applied'
    assert not side.exists()
    side.write_bytes(previous)
    assert store.linked_command_id(first) is None
    assert side.read_bytes() == previous
    again = cmd.model_copy(update={'commandId': uuid4()})
    assert service.register_linked(again, record, session=session).status == 'applied'
    assert store.linked_command_id(first) == again.commandId
    side.write_bytes(previous)
    assert store.linked_command_id(first) is None


def test_rename_does_not_invalidate_the_original_declaration(linked):
    store, session, cmd, record, side = linked
    CreationAssets(store).register_linked(cmd, record, session=session)
    aid = upload_asset_id(cmd.projectId, cmd.payload.uploadHandle)
    before = side.read_bytes()
    edit = parse_command(dict(type='asset.updateMetadata', commandId=uuid4(), projectId=cmd.projectId,
        payload=dict(assetId=aid, name='renamed.png'),
        expectedVersions=[dict(objectType='asset', id=aid, revision=1)]))
    assert store.execute(edit, session=session).status == 'applied'
    asset, = store.snapshot(cmd.projectId).assets
    assert asset.revision == 2 and store.linked_command_id(asset) == cmd.commandId
    assert side.read_bytes() == before

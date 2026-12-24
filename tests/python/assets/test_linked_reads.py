"""Published media reads and cross-project staging."""
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4

import pytest

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.linked_bindings import MediaBindings
from test_linked_registration import linked, command

pytestmark = pytest.mark.cpu


@pytest.fixture
def published(linked, tmp_path):
    store, session, cmd, record, side = linked
    db = store.media_bindings = MediaBindings(store, tmp_path / 'profile')
    service = CreationAssets(store)
    source = tmp_path / 'frame.png'
    with db.registration(cmd, record, source):
        assert service.register_linked(cmd, record, session=session).status == 'applied'
        assert db.activate(cmd.projectId, cmd.commandId)
    asset, = store.snapshot(cmd.projectId).assets
    return service, session, asset, source, side


def test_stage_copy_verifies_written_bytes_before_ready(published, monkeypatch):
    service, session, asset, source, _ = published
    handle = uuid4()
    changed = source.read_bytes() + b'changed'
    monkeypatch.setattr(service, 'open_media', lambda *args, **kwargs: (BytesIO(changed), asset))
    with pytest.raises(ProjectError) as error:
        service.stage_copy(asset.projectId, handle, session, asset.projectId, asset.id, asset.fingerprint)
    assert error.value.code == 'content_changed'
    assert not list(service.projects.state_dir.rglob('ready.json'))
    assert not list(service.projects.state_dir.rglob('.partial-*'))


def test_cross_project_copy_does_not_require_source_lease(published):
    service, session, asset, source, _ = published
    store = service.projects
    store.local.release(session)
    target, handle, target_session = uuid4(), uuid4(), str(uuid4())
    store.execute(command(target, 'project.create', name='Copy'))
    store.open(target, target_session)
    service.stage_copy(target, handle, target_session, asset.projectId, asset.id, asset.fingerprint)
    result = service.execute(command(target, 'asset.import', uploadHandle=handle, expectedKind='image',
                                     name=asset.name), session=target_session)
    assert result.status == 'applied'
    copied, = store.snapshot(target).assets
    assert copied.id != asset.id and copied.fingerprint == asset.fingerprint
    source.unlink()
    stream, _ = service.open_media(target, copied.id)
    with stream:
        assert len(stream.read()) == asset.metadata.size
    assert not store.media_bindings.binding(target, copied.id)


def test_display_rechecks_identity_and_never_falls_back_from_corrupt_managed(published):
    service, _, asset, source, side = published
    original = source.read_bytes()
    pid = asset.projectId
    assert service.media_file_present(side.parent, asset)
    stream, _ = service.open_media(pid, asset.id, purpose='display')
    with stream:
        assert stream.read() == original
    assert service.projects.media_bindings.binding(pid, asset.id).verified_signature
    target = side.parent / asset.path
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(b'invalid')
    with pytest.raises(ProjectError) as error:
        service.open_media(pid, asset.id, purpose='display')
    assert error.value.code == 'storage_unavailable'
    target.unlink()
    source.write_bytes(b'!' + original[1:])
    with pytest.raises(ProjectError) as error:
        service.open_media(pid, asset.id, purpose='display')
    assert error.value.code == 'content_changed'
    assert not service.media_file_present(side.parent, asset)
    source.unlink()
    with pytest.raises(ProjectError) as error:
        service.open_media(pid, asset.id, purpose='display')
    assert error.value.code == 'source_offline'


def test_timeline_uses_authorized_original_outside_publication_lock(published, monkeypatch):
    from opendirector.application.creation.creation_canvas import asset_ref

    service, session, asset, source, _ = published
    store, pid = service.projects, asset.projectId
    clip = dict(id='a', resource=dict(asset=asset_ref(asset), title=asset.name), inPoint=0, outPoint=4)
    document = dict(id=uuid4(), projectId=pid, kind='timeline',
                    data=dict(fps=30, width=1920, height=1080,
                              tracks=[dict(id='visual', kind='visual', title='Visual', clips=[clip])]))
    cmd = command(pid, 'editor.create', document=document)
    open_media = store.media_bindings.open_media
    calls = []

    def checked(*args, **kwargs):
        assert not store._publication_lock(pid).is_locked
        calls.append(args[0].id)
        return open_media(*args, **kwargs)

    monkeypatch.setattr(store.media_bindings, 'open_media', checked)
    receipt = store.execute(cmd, session=session, source='agent')
    assert receipt.status == 'applied', receipt
    assert calls == [asset.id]
    source.unlink()
    assert store.execute(cmd, session=session, source='agent') == receipt
    assert calls == [asset.id]
    snapshot = store.snapshot(pid)
    assert snapshot.editorDocuments[0].data.tracks[0].clips[0].resource.asset == asset_ref(asset)
    rejected = command(pid, 'editor.create', document={**document, 'id': uuid4()})
    failed = store.execute(rejected, session=session)
    assert failed.status == 'rejected'
    assert store.execute(rejected, session=session) == failed
    assert calls == [asset.id, asset.id]


def test_published_reads_honor_binding_changes_and_preserve_managed_output_rule(published):
    service, _, asset, _, _ = published
    store, pid = service.projects, asset.projectId
    snapshot = store.snapshot(pid)
    service.prepare_references(snapshot, {asset.id})
    assert service.reference_available(pid, asset.id, snapshot=snapshot) == asset
    with pytest.raises(ProjectError):
        service.require_managed_output(snapshot, asset)
    stream, _ = service.open_media(pid, asset.id, purpose='display')
    with stream:
        with store.media_bindings._db(write=True) as db:
            db.execute('UPDATE linked_media_bindings SET binding_version=2, verified_signature=NULL')
        with pytest.raises(ProjectError):
            stream.read(1)
        with pytest.raises(ProjectError):
            service.reference_available(pid, asset.id, snapshot=snapshot)


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='requires FFmpeg')
def test_verified_link_can_be_previewed_and_trimmed_as_an_agent(linked, tmp_path, monkeypatch):
    from hashlib import sha256
    from opendirector.application.creation.creation_canvas import asset_ref

    store, session, original, _, side = linked
    pid = original.projectId
    service = CreationAssets(store)
    bindings = store.media_bindings = MediaBindings(store, tmp_path / 'profile')
    path = tmp_path / 'clip.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=64x48:r=20',
                    '-t', '1', '-c:v', 'libx264', str(path)], check=True)
    kind, metadata, signature = bindings.probe(path)
    fingerprint = 'sha256:' + sha256(path.read_bytes()).hexdigest()
    record = bindings.verified_record(kind=kind, metadata=metadata, fingerprint=fingerprint)
    cmd = command(pid, 'asset.import', uploadHandle=uuid4(), expectedKind=kind, name=path.name)
    with bindings.registration(cmd, record, path):
        assert service.register_linked(cmd, record, session=session).status == 'applied'
        assert bindings.activate(pid, cmd.commandId, verified_signature=signature)
    asset, = store.snapshot(pid).assets
    with monkeypatch.context() as patch:
        patch.setattr(shutil, 'copyfileobj', lambda *a, **kw: pytest.fail('preview copied the original'))
        preview = service.preview(pid, asset.id, tmp_path / 'previews')
        assert Path(preview['preview']['path']).read_bytes().startswith(b'\xff\xd8')
        assert service.thumbnail(pid, asset.id)[0].startswith(b'RIFF')
    node = uuid4()
    show = command(pid, 'canvas.show', item=dict(id=node, projectId=pid, kind='video',
                   binding=dict(role='material', objectRef=asset_ref(asset))))
    assert store.execute(show, session=session).status == 'applied'
    from opendirector.application.creation.canvas_sources import CanvasSources
    sources = CanvasSources(store)
    row, = sources.list(pid)
    with monkeypatch.context() as patch:
        patch.setattr(CreationAssets, 'read_input', lambda *a, **kw: pytest.fail('full input read'))
        thumb, info = sources.media(pid, node, row['revision'], 'main', thumbnail=True)
        assert info['kind'] == 'image' and thumb.startswith(b'RIFF')
    trim = parse_command(dict(commandId=uuid4(), projectId=pid, type='video.trim',
        expectedVersions=[dict(objectType='canvas_item', id=node, revision=1)],
        payload=dict(sourceItemId=node, source=asset_ref(asset), startSeconds=.1, endSeconds=.7, name='short.mp4')))
    result = store.execute(trim, session=session, source='agent')
    assert result.status == 'applied', result
    saved = store.snapshot(pid)
    output, = [a for a in saved.assets if a.id != asset.id]
    assert (side.parent / output.path).is_file() and not (side.parent / asset.path).exists()
    assert output.provenance.source == 'edited' and output.provenance.sources == (asset_ref(asset),)
    assert abs(output.metadata.durationSeconds - .6) < .1
    assert 'sha256:' + sha256(path.read_bytes()).hexdigest() == fingerprint


def test_status_polls_reuse_playback_chain_check_but_recheck_disk(published, monkeypatch):
    service, _, asset, source, sidecar = published
    store, pid = service.projects, asset.projectId
    with service.open_media(pid, asset.id, purpose='display')[0]:
        pass
    monkeypatch.setattr(store, '_history', lambda *a, **kw: pytest.fail('rescanned unchanged chain'))
    assert store.media_bindings.status(pid)[0]['status'] == 'online'
    source.unlink()
    assert store.media_bindings.status(pid)[0]['status'] == 'offline'
    sidecar.write_bytes(b'')
    with pytest.raises(ProjectError) as error:
        store.media_bindings.status(pid)
    assert error.value.code == 'storage_unavailable'


def test_status_never_reports_unverified_same_size_edit_online(published):
    import os
    service, _, asset, source, _ = published
    pid = asset.projectId
    db = service.projects.media_bindings
    with service.open_media(pid, asset.id, purpose='display')[0]:
        pass
    before = source.stat()
    source.write_bytes(b'x' * before.st_size)
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 5000000000))
    assert db.status(pid)[0]['status'] == 'unverified' and not db._inflight
    with pytest.raises(ProjectError) as error:
        service.open_media(pid, asset.id, purpose='display')
    assert error.value.code == 'content_changed'
    assert db.status(pid)[0]['status'] == 'content_changed'
    assert MediaBindings(service.projects, source.parent / 'profile').status(pid)[0]['status'] == 'unverified'


def test_local_tool_uses_verified_original_without_enabling_provider_reads(published):
    from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
    service, _, asset, source, side = published
    tools = CreationToolAssets(service.projects)
    assert tools.read_bytes(asset.projectId, asset.id) == source.read_bytes()
    assert not (side.parent / asset.path).exists()
    with pytest.raises(ProjectError):
        tools.read_bytes(asset.projectId, asset.id, local=False)
    source.write_bytes(b'z' * source.stat().st_size)
    with pytest.raises(ProjectError):
        tools.read_bytes(asset.projectId, asset.id)


def test_workshop_local_copy_and_library_use_verified_source(published, tmp_path):
    from opendirector.application.character_workshop import CharacterWorkshop
    from opendirector.application.creation.creation_canvas import asset_ref
    from opendirector.application.library.library import Library

    service, _, asset, source, side = published
    workshop = CharacterWorkshop(service.projects, None)
    output = tmp_path / 'frame-copy.png'
    workshop.copy(asset.projectId, asset_ref(asset), output, local=True)
    assert output.read_bytes() == source.read_bytes()
    with pytest.raises(ProjectError):
        workshop.copy(asset.projectId, asset_ref(asset), output)
    library = Library(service.projects)
    item = library.add_from_canvas(asset.projectId, asset.id)
    assert library.content(item.id)[0] == source.read_bytes()
    assert not (side.parent / asset.path).exists()


@pytest.mark.parametrize('existing', [False, True])
def test_subject_shown_and_referenced_in_one_batch(published, existing):
    from opendirector.application.creation.creation_canvas import asset_ref
    service, session, asset, _, _ = published
    pid, doc, node, spec = asset.projectId, uuid4(), uuid4(), uuid4()
    document = dict(id=doc, projectId=pid, kind='subject', data=dict(main=asset_ref(asset)))
    if existing:
        create = command(pid, 'editor.create', document=document)
        assert service.projects.execute(create, session=session).status == 'applied'
    operations = [] if existing else [dict(type='editor.create', payload=dict(document=document))]
    batch = command(pid, 'creation.batch', operations=operations + [
        dict(type='canvas.show', payload=dict(item=dict(id=node, projectId=pid, kind='subject',
             binding=dict(role='editor', objectRef=dict(id=doc, kind='subject'))))),
        dict(type='canvas.createGeneration', payload=dict(
            spec=dict(id=spec, projectId=pid, kind='image', purpose='generation'),
            item=dict(id=uuid4(), projectId=pid, kind='image', binding=dict(role='generation', objectRef=dict(id=spec))),
            references=[dict(id=uuid4(), projectId=pid, targetSpecId=spec, binding='follow_current', source=dict(id=node))]))
    ])
    receipt = service.projects.execute(batch, session=session)
    assert receipt.status == 'applied', receipt.issues
    assert service.projects.snapshot(pid).references[0].source.id == node


def test_local_resize_accepts_and_uses_linked_input(published):
    import asyncio
    from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
    from opendirector.application.media_tools.tool_tasks import ToolTasks
    from opendirector.infrastructure.model_configs import ModelConfigs
    service, session, asset, _, side = published
    store = service.projects
    pid = str(asset.projectId)

    async def resize():
        tasks = ToolTasks(store.local, ModelConfigs(store.local.repository), CreationToolAssets(store), projects=store)
        try:
            task = await tasks.submit(pid, dict(id=str(uuid4()), tool='multi-size', sourceAssetIds=[str(asset.id)],
                boxes=[], parameters=dict(aspectRatio='custom', outputWidth=128, outputHeight=96)), session)
            await asyncio.gather(*tasks.jobs.values())
            return tasks.get(pid, task['id'])
        finally:
            await tasks.close()

    result = asyncio.run(resize())
    assert result['status'] == 'succeeded', result
    assert result['outputs'] and not (side.parent / asset.path).exists()


def test_failed_range_verification_only_rescans_on_explicit_retry(published, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from opendirector.infrastructure import linked_bindings
    from opendirector_api.main import create_app

    service, session, asset, source, _ = published
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session, 'Range': 'bytes=0-0'}
    url = f'/api/creation/projects/{asset.projectId}/assets/{asset.id}/content'
    app = create_app(service.projects.local, desktop_media=(tmp_path / 'profile', 'b' * 64))
    scans = []

    def fail(*args, **kwargs):
        scans.append(1)
        raise OSError('read failed')

    with TestClient(app, headers=headers) as client:
        with monkeypatch.context() as patch:
            patch.setattr(linked_bindings, 'stream_identity', fail)
            for _ in range(3):
                response = client.get(url)
                assert response.status_code == 409
                assert 'storage_unavailable' in response.text
            assert scans == [1]
        response = client.get(url, params={'retryVerification': True})
        assert response.status_code == 206 and response.content == source.read_bytes()[:1]
        assert client.get(url).status_code == 206


def test_canvas_source_media_streams_range_without_full_read(published, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from opendirector.application.creation.canvas_sources import CanvasSources
    from opendirector.application.creation.creation_canvas import asset_ref
    from opendirector_api.main import create_app

    service, session, asset, source, _ = published
    pid = asset.projectId
    node = uuid4()
    show = command(
        pid, 'canvas.show',
        item=dict(id=node, projectId=pid, kind='image', binding=dict(role='material', objectRef=asset_ref(asset))),
    )
    assert service.projects.execute(show, session=session).status == 'applied'
    row, = CanvasSources(service.projects).list(pid)
    original = source.read_bytes()
    url = f'/api/library/canvases/{pid}/nodes/{node}/media/main'
    app = create_app(service.projects.local, desktop_media=(tmp_path / 'profile', 'b' * 64))
    monkeypatch.setattr(CreationAssets, 'read_input', lambda *a, **kw: pytest.fail('full read_input called'))
    with TestClient(app, headers={'X-OpenDirector-Request': '1'}) as client:
        response = client.get(url, params={'revision': row['revision']}, headers={'Range': 'bytes=0-63'})
        assert response.status_code == 206, response.text
        assert response.headers['accept-ranges'] == 'bytes'
        assert response.headers['content-range'] == f'bytes 0-63/{len(original)}'
        assert response.content == original[:64]
        invalid = client.get(url, params={'revision': row['revision']}, headers={'Range': f'bytes={len(original) + 10}-'})
        assert invalid.status_code == 416


def test_oversized_linked_input_rejected_before_reading_bytes(published, monkeypatch):
    import asyncio
    from opendirector.application.library import creation_assets
    from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
    from opendirector.application.media_tools.tool_tasks import ToolTasks
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector_api.localization import localized_error_for_language

    service, session, asset, _, _ = published
    monkeypatch.setattr(creation_assets, 'MAX_IN_MEMORY_INPUT_BYTES', 16)
    monkeypatch.setattr(service, 'open_media', lambda *a, **kw: pytest.fail('open_media called for oversized input'))
    with pytest.raises(ProjectError) as error:
        service.read_input(asset.projectId, asset.id, max_bytes=16)
    assert error.value.status == 413 and error.value.code == 'media_too_large'
    assert 'memory limit' in localized_error_for_language('en-US', chinese=str(error.value), status=413, code='media_too_large')

    store = service.projects
    pid = str(asset.projectId)

    async def submit_oversized():
        tasks = ToolTasks(store.local, ModelConfigs(store.local.repository), CreationToolAssets(store), projects=store)
        try:
            with pytest.raises(ProjectError) as rejected:
                await tasks.submit(
                    pid,
                    dict(
                        id=str(uuid4()), tool='multi-size', sourceAssetIds=[str(asset.id)],
                        boxes=[], parameters=dict(aspectRatio='custom', outputWidth=128, outputHeight=96),
                    ),
                    session,
                )
            assert rejected.value.status == 413 and rejected.value.code == 'media_too_large'
            assert not tasks.jobs
        finally:
            await tasks.close()

    asyncio.run(submit_oversized())


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='requires FFmpeg')
def test_video_compress_uses_file_backed_input_without_read_input(linked, tmp_path, monkeypatch):
    import asyncio
    from hashlib import sha256
    from opendirector.application.library import creation_assets
    from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
    from opendirector.application.media_tools.tool_tasks import ToolTasks
    from opendirector.infrastructure.model_configs import ModelConfigs

    store, session, original, _, side = linked
    pid = original.projectId
    service = CreationAssets(store)
    bindings = store.media_bindings = MediaBindings(store, tmp_path / 'profile')
    path = tmp_path / 'compress-source.mp4'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=green:s=64x48:r=10', '-t', '0.5', '-c:v', 'libx264', str(path)],
        check=True,
    )
    kind, metadata, signature = bindings.probe(path)
    fingerprint = 'sha256:' + sha256(path.read_bytes()).hexdigest()
    record = bindings.verified_record(kind=kind, metadata=metadata, fingerprint=fingerprint)
    cmd = command(pid, 'asset.import', uploadHandle=uuid4(), expectedKind=kind, name=path.name)
    with bindings.registration(cmd, record, path):
        assert service.register_linked(cmd, record, session=session).status == 'applied'
        assert bindings.activate(pid, cmd.commandId, verified_signature=signature)
    asset, = store.snapshot(pid).assets

    monkeypatch.setattr(creation_assets, 'MAX_IN_MEMORY_INPUT_BYTES', 1)
    monkeypatch.setattr(CreationAssets, 'read_input', lambda *a, **kw: pytest.fail('read_input called'))
    monkeypatch.setattr(CreationToolAssets, 'read_bytes', lambda *a, **kw: pytest.fail('read_bytes called'))

    async def compress():
        tasks = ToolTasks(store.local, ModelConfigs(store.local.repository), CreationToolAssets(store), projects=store)
        try:
            task = await tasks.submit(
                str(pid),
                dict(id=str(uuid4()), tool='video-compress', sourceAssetIds=[str(asset.id)], boxes=[], parameters=dict(preset='small')),
                session,
            )
            await asyncio.gather(*tasks.jobs.values())
            return tasks.get(str(pid), task['id'])
        finally:
            await tasks.close()

    result = asyncio.run(compress())
    assert result['status'] == 'succeeded', result
    assert len(result['outputs']) == 1
    output_asset = next(a for a in store.snapshot(pid).assets if a.id != asset.id)
    assert (side.parent / output_asset.path).is_file()
    assert not (side.parent / asset.path).exists()


def test_editor_save_preserves_unchanged_offline_linked_clip(published, tmp_path):
    from hashlib import sha256
    from opendirector.application.creation.creation_canvas import asset_ref

    service, session, asset, source, _ = published
    store, pid = service.projects, asset.projectId
    extra_source = tmp_path / 'second.png'
    extra_source.write_bytes(source.read_bytes() + b'second')
    bindings = store.media_bindings
    kind, metadata, signature = bindings.probe(extra_source)
    record = bindings.verified_record(kind=kind, metadata=metadata, fingerprint='sha256:' + sha256(extra_source.read_bytes()).hexdigest())
    extra_cmd = command(pid, 'asset.import', uploadHandle=uuid4(), expectedKind=kind, name=extra_source.name)
    with bindings.registration(extra_cmd, record, extra_source):
        assert service.register_linked(extra_cmd, record, session=session).status == 'applied'
        assert bindings.activate(pid, extra_cmd.commandId, verified_signature=signature)
    extra_asset = next(item for item in store.snapshot(pid).assets if item.id != asset.id)

    doc_id = uuid4()
    clip = dict(id='a', resource=dict(asset=asset_ref(asset), title=asset.name), inPoint=0, outPoint=4)
    document = dict(
        id=doc_id, projectId=pid, kind='timeline',
        data=dict(fps=30, width=1920, height=1080, tracks=[dict(id='visual', kind='visual', title='Visual', clips=[clip])]),
    )
    assert store.execute(command(pid, 'editor.create', document=document), session=session).status == 'applied'
    original_bytes = source.read_bytes()
    source.unlink()
    extra_source.unlink()

    edited_clip = {**clip, 'resource': dict(asset=asset_ref(asset), title='Renamed')}
    edited_doc = {
        **document,
        'revision': 1,
        'data': dict(fps=30, width=1920, height=1080, tracks=[dict(id='visual', kind='visual', title='Visual', clips=[edited_clip])]),
    }
    saved = store.execute(
        parse_command(dict(
            projectId=pid, commandId=uuid4(), type='editor.save',
            expectedVersions=[dict(objectType='editor_document', id=doc_id, revision=1)],
            payload=dict(document=edited_doc),
        )),
        session=session,
    )
    assert saved.status == 'applied', saved

    new_clip = dict(id='b', resource=dict(asset=asset_ref(extra_asset), title=extra_asset.name), inPoint=0, outPoint=4)
    with_new_offline = {
        **edited_doc,
        'revision': 2,
        'data': dict(fps=30, width=1920, height=1080, tracks=[dict(id='visual', kind='visual', title='Visual', clips=[edited_clip, new_clip])]),
    }
    rejected = store.execute(
        parse_command(dict(
            projectId=pid, commandId=uuid4(), type='editor.save',
            expectedVersions=[dict(objectType='editor_document', id=doc_id, revision=2)],
            payload=dict(document=with_new_offline),
        )),
        session=session,
    )
    assert rejected.status == 'rejected'
    assert '未找到原件' in rejected.issues[0].message, rejected.issues

    source.write_bytes(b'!' + original_bytes[1:])
    tampered = store.execute(
        parse_command(dict(
            projectId=pid, commandId=uuid4(), type='editor.save',
            expectedVersions=[dict(objectType='editor_document', id=doc_id, revision=2)],
            payload=dict(document={**edited_doc, 'revision': 2}),
        )),
        session=session,
    )
    assert tampered.status == 'rejected'
    assert '已变化' in tampered.issues[0].message, tampered.issues

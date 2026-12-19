"""Real committed commands: no alternate graph and no visible execution nodes."""
from io import BytesIO
import json
from uuid import uuid4

from PIL import Image
import pytest
from pydantic import ValidationError

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.creation.creation_canvas import CreationCanvas, asset_ref, resolved_inputs
from opendirector.domain.creation.base import digest
from opendirector.domain.creation.canvas import GroupCanvasItem, TextCanvasItem
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.run_layout import layout_storyboard
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.creation_records import CommitRecord
from opendirector.infrastructure.local_projects import LocalProjects
from project_paths import project_dir


pytestmark = pytest.mark.cpu


@pytest.fixture
def project(tmp_path):
    store = CreationProjects(LocalProjects(tmp_path))
    project_id = uuid4()
    assert send(store, project_id, 'project.create', name='Unified').status == 'applied'
    session = str(uuid4())
    store.open(project_id, session)
    return store, project_id, session


def send(store, project_id, kind, *, session=None, versions=(), **payload):
    command = parse_command(dict(commandId=uuid4(), projectId=project_id, type=kind,
                                expectedVersions=versions, payload=payload))
    return store.execute(command, session=session)


def ver(kind, obj):
    return dict(objectType=kind, id=obj.id, revision=obj.revision)


def media(project, kind='text', title='Source', purpose='draft'):
    store, project_id, session = project
    spec_id, item_id = uuid4(), uuid4()
    receipt = send(store, project_id, 'creation.batch', session=session, operations=[
        dict(type='generationSpec.create', payload=dict(spec=dict(id=spec_id, projectId=project_id, kind=kind, purpose=purpose))),
        dict(type='canvas.show', payload=dict(item=dict(id=item_id, projectId=project_id, kind=kind, title=title,
            binding=dict(role='empty', draftSpec=dict(id=spec_id)) if purpose == 'draft' else dict(role='generation', objectRef=dict(id=spec_id)))))])
    assert receipt.status == 'applied', receipt
    snapshot = store.snapshot(project_id)
    return next(i for i in snapshot.canvasItems if i.id == item_id), next(s for s in snapshot.generationSpecs if s.id == spec_id)


def text_material(project, title='Source', text='v1'):
    store, project_id, session = project
    item, _ = media(project, title=title)
    receipt = send(store, project_id, 'asset.writeText', session=session, name=title+'.md', text=text)
    assert receipt.status == 'applied'
    asset = store.snapshot(project_id).assets[-1]
    receipt = send(store, project_id, 'canvas.materialize', session=session, versions=[ver('canvas_item', item)], itemId=item.id, asset=asset_ref(asset))
    assert receipt.status == 'applied', receipt
    return store.snapshot(project_id).canvasItems[-1], asset


def image_material(project, title):
    store, project_id, session = project
    image = BytesIO()
    Image.new('RGB', (16, 16), 'blue').save(image, 'PNG')
    handle = uuid4()
    name = f'{title}.png'
    writer = CreationAssets(store).uploads.begin(project_id, handle, session, name, expected_kind='image')
    writer.write(image.getvalue())
    writer.finish()
    assert send(store, project_id, 'asset.import', session=session, uploadHandle=handle,
        name=name, expectedKind='image').status == 'applied'
    asset = store.snapshot(project_id).assets[-1]
    assert send(store, project_id, 'canvas.show', session=session, item=dict(id=uuid4(),
        projectId=project_id, kind='image', title=title,
        binding=dict(role='material', objectRef=asset_ref(asset)))).status == 'applied'
    return store.snapshot(project_id).canvasItems[-1], asset


def test_storyboard_layout_round_trips_through_existing_canvas_commands(project):
    store, pid, session = project
    source, asset = text_material(project, title='Script', text='Keep this source')
    assert send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', source)],
                itemId=source.id, locked=True).status == 'applied'
    before = store.snapshot(pid)

    def text(title, parent=None):
        return TextCanvasItem(id=uuid4(), projectId=pid, kind='text', title=title, parentId=parent,
                              binding=dict(role='empty', manualText=title))

    draft = [text('Source'), text('Overview')]
    for title in ('Scene A', 'Scene B'):
        group = GroupCanvasItem(id=uuid4(), projectId=pid, kind='group', title=title, width=800)
        draft.append(group)
        draft.extend(text(shot, group.id) for shot in ('01', '02', '03'))
    placed = layout_storyboard(before, tuple(draft))
    assert store.snapshot(pid) == before

    operations = [dict(type='canvas.show', payload=dict(
        item=item.model_dump(mode='json'), positionSpace='parent' if item.parentId else 'canvas',
    )) for item in placed]
    batch = parse_command(dict(type='creation.batch', commandId=uuid4(), projectId=pid,
                               payload=dict(operations=operations)))
    receipt = store.execute(batch, session=session)
    assert receipt.status == 'applied', receipt.issues
    assert store.execute(batch, session=session) == receipt

    reopened = CreationProjects(store.local)
    saved = reopened.snapshot(pid)
    assert saved.canvasItems == before.canvasItems + placed
    assert saved.assets == (asset,)
    assert saved.jobs == before.jobs
    assert saved.editorDocuments == before.editorDocuments
    assert saved.generationSpecs == before.generationSpecs
    assert set(CreationCanvas(reopened).projection(pid)['visibleItemIds']) == {
        source.id, *(item.id for item in placed)}

    last = saved.canvasItems[-1]
    assert last.position.y > saved.canvasItems[-2].position.y
    assert send(store, pid, 'canvas.move', session=session, versions=[ver('canvas_item', last)],
                items=[dict(itemId=last.id, positionSpace='parent', position=dict(x=30, y=310))]).status == 'applied'
    edited = reopened.snapshot(pid)
    assert edited.canvasItems[:-1] == saved.canvasItems[:-1]
    moved = edited.canvasItems[-1]
    assert (moved.id, moved.parentId, moved.binding) == (last.id, last.parentId, last.binding)
    assert (moved.position.x, moved.position.y) == (30, 310)
    assert store.execute(batch, session=session) == receipt
    assert reopened.snapshot(pid) == edited


def test_hidden_follow_source_reopens_with_stable_identity_and_duplicate_reference_is_noop(project):
    store, pid, session = project
    source, asset = text_material(project)
    target, spec = media(project)
    ref = dict(id=uuid4(), projectId=pid, binding='follow_current', source=dict(id=source.id), targetSpecId=spec.id)
    receipt = send(store, pid, 'reference.add', session=session,
        versions=[ver('generation_spec', spec), ver('canvas_item', target)], reference=ref)
    assert receipt.status == 'applied', receipt
    current = store.snapshot(pid)
    assert current.canvasItems[-1].binding.role == 'generation'
    assert resolved_inputs(current, spec.id)[0].asset.assetId == asset.id
    ref['id'] = uuid4()
    spec = current.generationSpecs[-1]
    assert send(store, pid, 'reference.add', session=session, versions=[ver('generation_spec', spec)], reference=ref).status == 'noop'
    assert send(store, pid, 'canvas.hide', session=session, versions=[ver('canvas_item', source)], itemId=source.id).status == 'applied'
    reloaded = CreationProjects(LocalProjects(store.local.repository))
    current = reloaded.snapshot(pid)
    assert not current.canvasItems[0].visible
    assert resolved_inputs(current, spec.id)[0].asset.assetId == asset.id
    hidden = current.canvasItems[0]
    assert send(reloaded, pid, 'canvas.show', session=session, versions=[ver('canvas_item', hidden)], item=hidden).status == 'applied'
    assert len(reloaded.snapshot(pid).canvasItems) == 2


def test_projection_reuses_read_basis_checks_each_asset_once_and_rechecks_changed_files(project, monkeypatch):
    store, pid, session = project
    source, asset = text_material(project, text='v1')
    target, spec = media(project)
    assert send(store, pid, 'reference.add', session=session,
        versions=[ver('generation_spec', spec), ver('canvas_item', target)],
        reference=dict(id=uuid4(), projectId=pid, binding='follow_current', source=dict(id=source.id), targetSpecId=spec.id)).status == 'applied'
    canvas = CreationCanvas(store)
    loads, checks = [], []
    load, check = store._load, canvas.assets.check_reference_media
    def loading(*args, **kwargs):
        loads.append(1)
        return load(*args, **kwargs)
    def checking(stream, asset):
        checks.append(asset.id)
        assert asset.projectId == pid
        return check(stream, asset)
    monkeypatch.setattr(store, '_load', loading)
    monkeypatch.setattr(canvas.assets, 'check_reference_media', checking)
    projection = canvas.projection(pid)
    # The command above just published this head, so it may already be in hand;
    # the invariant is that a projection never loads the project more than once.
    assert len(loads) <= 1 and checks == [asset.id]
    assert projection['edges'][0]['state'] != 'unavailable'
    file = project_dir(store, pid) / asset.path
    original = file.read_bytes()
    file.write_bytes(b'v2')  # Same length; cached verification must still invalidate.
    assert canvas.projection(pid)['edges'][0]['state'] == 'unavailable'
    file.write_bytes(original)
    assert canvas.projection(pid)['edges'][0]['state'] != 'unavailable'
    file.unlink()
    assert canvas.projection(pid)['edges'][0]['state'] == 'unavailable'


@pytest.mark.parametrize('asset_name', ['opening-shot.md', '开场 场景.md', 'épisode 01.md'])
def test_material_title_defaults_only_when_omitted(project, asset_name):
    store, project_id, session = project
    assert send(store, project_id, 'asset.writeText', session=session, name=asset_name, text='Dawn').status == 'applied'
    asset = store.snapshot(project_id).assets[-1]
    variants = [({}, asset.name), ({'title': ''}, ''), ({'title': '改名 Opening'}, '改名 Opening')]
    expected = {}
    operations = []
    for title_fields, title in variants:
        item_id = uuid4()
        expected[item_id] = title
        operations.append(dict(type='canvas.show', payload=dict(item=dict(
            id=item_id, projectId=project_id, kind='text',
            binding=dict(role='material', objectRef=asset_ref(asset)), **title_fields))))
    receipt = send(store, project_id, 'creation.batch', session=session, operations=operations)
    assert receipt.status == 'applied', receipt
    reopened = CreationProjects(LocalProjects(store.local.repository))
    assert {item.id: item.title for item in reopened.snapshot(project_id).canvasItems} == expected


def test_blank_rejected_and_batch_rolls_back_all_earlier_operations(project):
    store, pid, session = project
    source, _ = media(project)
    target, spec = media(project)
    before = store.snapshot(pid)
    receipt = send(store, pid, 'creation.batch', session=session,
        versions=[ver('canvas_item', target), ver('generation_spec', spec)], operations=[
            dict(type='canvas.update', payload=dict(itemId=target.id, title='Should roll back')),
            dict(type='reference.add', payload=dict(reference=dict(id=uuid4(), projectId=pid, binding='follow_current',
                source=dict(id=source.id), targetSpecId=spec.id)))])
    assert receipt.status == 'rejected'
    assert store.snapshot(pid) == before


def test_concurrent_move_and_locked_parent_do_not_overwrite_newer_state(project):
    store, pid, session = project
    item, _ = media(project)
    first = send(store, pid, 'canvas.move', session=session, versions=[ver('canvas_item', item)], items=[dict(itemId=item.id, position=dict(x=100, y=42))])
    assert first.status == 'applied'
    assert send(store, pid, 'canvas.move', session=session, versions=[ver('canvas_item', item)], items=[dict(itemId=item.id, position=dict(x=0, y=0))]).status == 'rejected'
    moved = store.snapshot(pid).canvasItems[0]
    assert moved.position.x == 100
    assert send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', moved)], itemId=moved.id, locked=True).status == 'applied'
    locked = store.snapshot(pid).canvasItems[0]
    assert send(store, pid, 'canvas.hide', session=session, versions=[ver('canvas_item', locked)], itemId=locked.id).status == 'rejected'


@pytest.mark.parametrize('binding', ['follow_current', 'pinned'])
def test_frame_mode_limits_current_image_sources_and_rejects_over_limit_mode_switch(project, binding):
    from io import BytesIO
    from PIL import Image
    from opendirector.application.library.creation_assets import CreationAssets
    store, pid, session = project
    assets = CreationAssets(store)
    sources = []
    for index in range(3):
        image = BytesIO()
        Image.new('RGB', (8, 8), (index * 40, 50, 80)).save(image, 'PNG')
        handle = uuid4()
        writer = assets.uploads.begin(pid, handle, session, f'frame-{index}.png', expected_kind='image')
        writer.write(image.getvalue()); writer.finish()
        assert send(store, pid, 'asset.import', session=session, uploadHandle=handle, name=f'frame-{index}.png', expectedKind='image').status == 'applied'
        asset = store.snapshot(pid).assets[-1]
        node_id = uuid4()
        assert send(store, pid, 'canvas.show', session=session,
            item=dict(id=node_id, projectId=pid, kind='image', binding=dict(role='material', objectRef=asset_ref(asset)))).status == 'applied'
        sources.append((node_id, asset))
    target, spec = media(project, 'video')
    def connect(index):
        current = store.snapshot(pid)
        node_id, asset = sources[index]
        ref = dict(id=uuid4(), projectId=pid, targetSpecId=spec.id, binding=binding,
            source=dict(id=node_id) if binding == 'follow_current' else asset_ref(asset), order=index)
        return send(store, pid, 'reference.add', session=session, reference=ref,
            versions=[ver('generation_spec', current.generationSpecs[-1]), ver('canvas_item', current.canvasItems[-1])])
    assert connect(0).status == 'applied'
    assert connect(1).status == 'applied'
    before = store.snapshot(pid)
    rejected = connect(2)
    assert rejected.status == 'rejected' and '最多连接 2' in rejected.issues[0].message
    assert store.snapshot(pid) == before
    source = before.canvasItems[0]
    assert send(store, pid, 'canvas.hide', session=session, versions=[ver('canvas_item', source)], itemId=source.id).status == 'applied'
    # A hidden display does not free an active reference's business slot.
    hidden_limit = connect(2)
    assert hidden_limit.status == 'rejected' and '最多连接 2' in hidden_limit.issues[0].message
    spec = store.snapshot(pid).generationSpecs[-1]
    reference_spec = spec.model_copy(update={'parameters': spec.parameters.model_copy(update={'videoMode': 'reference'})})
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)], spec=reference_spec).status == 'applied'
    assert connect(2).status == 'applied'
    hidden = store.snapshot(pid).canvasItems[0]
    assert send(store, pid, 'canvas.show', session=session, versions=[ver('canvas_item', hidden)], item=hidden).status == 'applied'
    current = store.snapshot(pid).generationSpecs[-1]
    rejected = send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', current)],
        spec=current.model_copy(update={'parameters': current.parameters.model_copy(update={'videoMode': 'first_frame'})}))
    assert rejected.status == 'rejected' and '最多连接 2' in rejected.issues[0].message
    assert store.snapshot(pid).generationSpecs[-1].parameters.videoMode == 'reference'


def test_subject_reference_freezes_document_and_expands_assets(project):
    store, pid, session = project
    # Subject main images are real inspected uploads, not a synthetic subject asset.
    from PIL import Image
    from io import BytesIO
    from opendirector.application.library.creation_assets import CreationAssets
    assets = CreationAssets(store)
    image = BytesIO()
    Image.new('RGB', (32, 32), 'blue').save(image, 'PNG')
    handle = uuid4()
    writer = assets.uploads.begin(pid, handle, session, 'subject.png', expected_kind='image')
    writer.write(image.getvalue())
    writer.finish()
    assert send(store, pid, 'asset.import', session=session, uploadHandle=handle, name='subject.png', expectedKind='image').status == 'applied'
    asset = store.snapshot(pid).assets[-1]
    doc_id, item_id = uuid4(), uuid4()
    assert send(store, pid, 'creation.batch', session=session, operations=[
        dict(type='editor.create', payload=dict(document=dict(id=doc_id, projectId=pid, kind='subject', data=dict(main=asset_ref(asset))))),
        dict(type='canvas.show', payload=dict(item=dict(id=item_id, projectId=pid, kind='subject', binding=dict(role='editor', objectRef=dict(id=doc_id, kind='subject')))))
    ]).status == 'applied'
    target, spec = media(project, 'image')
    receipt = send(store, pid, 'reference.add', session=session, versions=[ver('canvas_item', target), ver('generation_spec', spec)],
        reference=dict(id=uuid4(), projectId=pid, targetSpecId=spec.id, binding='follow_current', source=dict(id=item_id)))
    assert receipt.status == 'applied', receipt
    resolved = resolved_inputs(store.snapshot(pid), spec.id)
    assert resolved[0].documentVersion.id == doc_id
    assert resolved[0].subjectRole == 'main'
    assert len(store.snapshot(pid).assets) == 1
    # Subject descriptions are persisted user annotations, not model inputs.
    from opendirector.domain.creation.generation import InputSnapshot
    from test_creation_contracts import model, model_snapshot
    config = model()
    input_spec = store.snapshot(pid).generationSpecs[-1].model_copy(update={'modelConfigId': config.id})
    before = InputSnapshot(spec=input_spec, model=model_snapshot(config), references=resolved)
    document = store.snapshot(pid).editorDocuments[-1]
    note = 'Private subject annotation, excluded from generation'
    updated = document.model_dump(mode='json')
    updated['data']['description'] = note
    assert send(store, pid, 'editor.save', session=session, versions=[ver('editor_document', document)],
        document=updated).status == 'applied'
    after = InputSnapshot(spec=input_spec, model=model_snapshot(config), references=resolved_inputs(store.snapshot(pid), spec.id))
    assert store.snapshot(pid).editorDocuments[-1].data.description == note
    assert all(reference.asset.kind == 'image' for reference in after.references)
    assert note not in after.model_dump_json()
    assert after.references[0].documentVersion.revision > before.references[0].documentVersion.revision
    assert before.fingerprint() == after.fingerprint()


def test_hidden_group_projection_and_show_child_restore_ancestor_identity(project):
    store, pid, session = project
    child, asset = text_material(project)
    parent_id = uuid4()
    assert send(store, pid, 'creation.batch', session=session, versions=[ver('canvas_item', child)], operations=[
        dict(type='canvas.show', payload=dict(item=dict(id=parent_id, projectId=pid, kind='group'))),
        dict(type='canvas.update', payload=dict(itemId=child.id, parentId=parent_id))]).status == 'applied'
    parent = store.snapshot(pid).canvasItems[-1]
    assert send(store, pid, 'canvas.hide', session=session, versions=[ver('canvas_item', parent)], itemId=parent.id).status == 'applied'
    projection = CreationCanvas(store).projection(pid)
    assert not projection['visibleItemIds']
    assert set(projection['hiddenItemIds']) == {child.id, parent.id}
    snapshot = store.snapshot(pid)
    current_child, current_parent = snapshot.canvasItems
    assert send(store, pid, 'canvas.show', session=session, versions=[ver('canvas_item', current_child), ver('canvas_item', current_parent)], item=current_child).status == 'applied'
    assert set(CreationCanvas(store).projection(pid)['visibleItemIds']) == {child.id, parent.id}
    assert len(store.snapshot(pid).assets) == 1


def test_reveal_batch_preserves_content_and_groups_rejects_stale_input_and_undoes_visibility(project):
    store, pid, session = project
    first, _ = text_material(project, title='First')
    second, _ = text_material(project, title='Second')
    target, spec = media(project)
    parent_id = uuid4()
    assert send(store, pid, 'creation.batch', session=session,
        versions=[ver('canvas_item', first), ver('canvas_item', second), ver('canvas_item', target), ver('generation_spec', spec)], operations=[
            dict(type='canvas.show', payload=dict(item=dict(id=parent_id, projectId=pid, kind='group'))),
            *[dict(type='canvas.update', payload=dict(itemId=item.id, parentId=parent_id)) for item in (first, second)],
            *[dict(type='reference.add', payload=dict(reference=dict(id=uuid4(), projectId=pid,
                binding='follow_current', source=dict(id=item.id), targetSpecId=spec.id, order=index)))
                for index, item in enumerate((first, second))],
        ]).status == 'applied'
    parent = store.snapshot(pid).canvasItems[-1]
    assert send(store, pid, 'canvas.hide', session=session,
        versions=[ver('canvas_item', parent)], itemId=parent.id).status == 'applied'
    before = store.snapshot(pid)
    sources = [item for item in before.canvasItems if item.id in {first.id, second.id}]
    operations = [dict(type='canvas.show', payload=dict(item=item)) for item in sources]
    versions = [ver('canvas_item', item) for item in before.canvasItems]
    # Concurrent changes reject the whole reveal, including its ancestor group.
    assert send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', sources[1])],
        itemId=second.id, title='New title while hidden').status == 'applied'
    current = store.snapshot(pid)
    assert send(store, pid, 'creation.batch', session=session, versions=versions, operations=operations).status == 'rejected'
    assert store.snapshot(pid) == current
    sources = [item for item in current.canvasItems if item.id in {first.id, second.id}]
    receipt = send(store, pid, 'creation.batch', session=session,
        versions=[ver('canvas_item', item) for item in current.canvasItems],
        operations=[dict(type='canvas.show', payload=dict(item=item)) for item in sources])
    assert receipt.status == 'applied', receipt
    after = store.snapshot(pid)
    assert set(CreationCanvas(store).projection(pid)['visibleItemIds']) == {item.id for item in after.canvasItems}
    for old, new in zip(current.canvasItems, after.canvasItems):
        assert old.model_dump(exclude={'visible', 'revision'}) == new.model_dump(exclude={'visible', 'revision'})
    for field in ('assets', 'generationSpecs', 'references', 'jobs', 'results', 'editorDocuments'):
        assert getattr(current, field) == getattr(after, field)
    assert send(store, pid, 'history.undo', session=session,
        versions=[ver('canvas_item', item) for item in after.canvasItems], targetCommandId=receipt.commandId).status == 'applied'
    assert CreationCanvas(store).projection(pid)['visibleItemIds'] == [target.id]


def test_missing_and_blank_text_sources_are_unavailable_and_cannot_be_connected(project):
    store, pid, session = project
    source, asset = text_material(project, text='   ')
    target, spec = media(project)
    projection = CreationCanvas(store).projection(pid)
    assert not projection['capabilities'][str(source.id)].canUseAsReference
    receipt = send(store, pid, 'reference.add', session=session, versions=[ver('canvas_item', target), ver('generation_spec', spec)],
        reference=dict(id=uuid4(), projectId=pid, targetSpecId=spec.id, binding='follow_current', source=dict(id=source.id)))
    assert receipt.status == 'rejected'
    assert not store.snapshot(pid).references
    (project_dir(store, pid) / asset.path).unlink()
    assert not CreationCanvas(store).projection(pid)['capabilities'][str(source.id)].canExport


def test_create_generation_is_visible_without_a_job_and_replayable(project):
    store, pid, session = project
    spec_id, item_id = uuid4(), uuid4()
    value = dict(commandId=uuid4(), projectId=pid, type='canvas.createGeneration', payload={
        'spec': dict(id=spec_id, projectId=pid, kind='image', purpose='generation', prompt='A lake'),
        'item': dict(id=item_id, projectId=pid, kind='image', title='Lake',
            binding=dict(role='generation', objectRef=dict(id=spec_id)))})
    command = parse_command(value)
    receipt = store.execute(command, session=session)
    assert receipt.status == 'applied', receipt.issues
    assert store.execute(command, session=session) == receipt
    snapshot = store.snapshot(pid)
    assert snapshot.canvasItems[0].visible
    assert snapshot.canvasItems[0].binding.objectRef.id == spec_id
    assert snapshot.generationSpecs[0].prompt == 'A lake'
    assert not snapshot.jobs
    undo = send(store, pid, 'history.undo', session=session,
        versions=[ver('canvas_item', snapshot.canvasItems[0])], targetCommandId=command.commandId)
    assert undo.status == 'applied', undo.issues
    undone = store.snapshot(pid)
    assert not any(item.visible for item in undone.canvasItems)


def test_create_generation_reference_failure_rolls_back(project):
    store, pid, session = project
    spec_id = uuid4()
    before = store.snapshot(pid)
    receipt = send(store, pid, 'canvas.createGeneration', session=session,
        spec=dict(id=spec_id, projectId=pid, kind='image', purpose='generation'),
        item=dict(id=uuid4(), projectId=pid, kind='image',
            binding=dict(role='generation', objectRef=dict(id=spec_id))),
        references=[dict(id=uuid4(), projectId=pid, targetSpecId=spec_id,
            binding='follow_current', source=dict(id=uuid4()))])
    assert receipt.status == 'rejected'
    assert store.snapshot(pid) == before


def test_create_generation_connects_existing_reference(project):
    store, pid, session = project
    source, _ = text_material(project)
    spec_id, item_id, reference_id = uuid4(), uuid4(), uuid4()
    receipt = send(store, pid, 'canvas.createGeneration', session=session,
        spec=dict(id=spec_id, projectId=pid, kind='text', purpose='generation', prompt='Continue the story'),
        item=dict(id=item_id, projectId=pid, kind='text',
            binding=dict(role='generation', objectRef=dict(id=spec_id))),
        references=[dict(id=reference_id, projectId=pid, targetSpecId=spec_id,
            binding='follow_current', source=dict(id=source.id))])
    assert receipt.status == 'applied', receipt.issues
    snapshot = store.snapshot(pid)
    assert next(ref for ref in snapshot.references if ref.id == reference_id).source.id == source.id
    assert next(item for item in snapshot.canvasItems if item.id == item_id).visible
    assert not snapshot.jobs


@pytest.mark.parametrize('batched', [False, True], ids=['direct', 'batch'])
@pytest.mark.parametrize(('orders', 'saved_orders', 'problem'), [
    pytest.param((0, 1), (0, 1), None, id='explicit'),
    pytest.param((None, None), (0, 1), None, id='omitted'),
    pytest.param((0, None), (0, 1), None, id='mixed-zero'),
    pytest.param((None, 7), (0, 7), None, id='mixed-custom'),
    pytest.param((None, 0), None, 'order_conflict', id='order-conflict'),
    pytest.param((None, None), None, 'missing', id='missing'),
    pytest.param((None, None), None, 'locked', id='locked'),
    pytest.param((None, None), None, 'blank', id='blank'),
    pytest.param((None, None), None, 'incompatible', id='incompatible'),
])
def test_create_generation_with_two_prompt_references(project, batched, orders, saved_orders, problem):
    store, pid, session = project
    first, first_asset = image_material(project, title='First')
    second, second_asset = text_material(project, title='Second', text='   ' if problem == 'blank' else 'v2')
    second_id = uuid4() if problem == 'missing' else second.id
    if problem == 'locked':
        locked = send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', second)],
            itemId=second.id, locked=True)
        assert locked.status == 'applied', locked.issues

    spec_id, item_id = uuid4(), uuid4()
    reference_ids = [uuid4(), uuid4()]
    kind = 'audio' if problem == 'incompatible' else 'image'
    references = [
        dict(id=ref_id, projectId=pid, targetSpecId=spec_id, binding='follow_current', source=dict(id=source_id))
        for ref_id, source_id in zip(reference_ids, [first.id, second_id])
    ]
    for reference, order in zip(references, orders):
        if order is not None:
            reference['order'] = order
    payload = dict(
        spec=dict(id=spec_id, projectId=pid, kind=kind, purpose='generation', promptContent=[
            dict(type='reference', referenceId=reference_ids[0]),
            dict(type='text', text=' and '),
            dict(type='reference', referenceId=reference_ids[1]),
        ]),
        item=dict(id=item_id, projectId=pid, kind=kind,
            binding=dict(role='generation', objectRef=dict(id=spec_id))),
        references=references,
    )
    command_args = dict(type='canvas.createGeneration', payload=payload)
    if batched:
        command_args = dict(type='creation.batch', payload=dict(operations=[
            dict(type='canvas.show', payload=dict(item=dict(id=uuid4(), projectId=pid, kind='group'))),
            command_args,
        ]))
    command = parse_command(dict(commandId=uuid4(), projectId=pid, **command_args))
    received = parse_command(command.model_dump(mode='json'))
    before = store.snapshot(pid)
    receipt = store.execute(received, session=session)

    reloaded = CreationProjects(LocalProjects(store.local.repository))
    snapshot = reloaded.snapshot(pid)
    assert not snapshot.jobs and not receipt.jobIds
    if problem is not None:
        expected_issue = {
            'order_conflict': ('invalid_input', None),
            'missing': ('missing_object', second_id),
            'locked': ('role_restricted', second_id),
            'blank': ('reference_invalid', second_asset.id),
            'incompatible': ('reference_invalid', reference_ids[1]),
        }[problem]
        assert receipt.status == 'rejected'
        assert [(issue.code, issue.objectId) for issue in receipt.issues] == [expected_issue]
        if problem == 'order_conflict':
            assert 'Reference order is duplicated for its target' in receipt.issues[0].message
        assert snapshot == before
        return

    assert receipt.status == 'applied', receipt.issues
    item = next(item for item in snapshot.canvasItems if item.id == item_id)
    assert item.visible and item.binding.objectRef.id == spec_id
    spec = next(spec for spec in snapshot.generationSpecs if spec.id == spec_id)
    assert spec.prompt == '@First and @Second'
    assert [part.referenceId for part in spec.promptContent if part.type == 'reference'] == reference_ids
    assert {ref.id: ref.order for ref in snapshot.references if ref.targetSpecId == spec_id} == dict(zip(reference_ids, saved_orders))
    assert [(ref.referenceId, ref.asset.assetId) for ref in resolved_inputs(snapshot, spec_id)] == [
        (reference_ids[0], first_asset.id), (reference_ids[1], second_asset.id),
    ]
    if orders in ((0, 1), (None, 7)):
        assert receipt.inputFingerprint == digest(received, context={'reference_order': 'legacy'})
    assert reloaded.execute(command, session=session) == receipt
    if orders[1] is None:
        references[1]['order'] = saved_orders[1]
        explicit_retry = parse_command(dict(commandId=command.commandId, projectId=pid, **command_args))
        assert reloaded.execute(explicit_retry, session=session) == receipt


@pytest.mark.parametrize('batched', [False, True], ids=['direct', 'batch'])
@pytest.mark.parametrize('legacy', [False, True], ids=['current', 'legacy'])
def test_create_generation_replay_uses_the_recorded_order_rule(project, batched, legacy):
    store, pid, session = project
    source, _ = image_material(project, 'Image')
    text, _ = text_material(project)
    spec_id = uuid4()
    references = [
        dict(id=uuid4(), projectId=pid, targetSpecId=spec_id, order=order,
            binding='follow_current', source=dict(id=item.id))
        for order, item in [(7, source), (0, text)]
    ]
    operation = dict(type='canvas.createGeneration', payload=dict(
        spec=dict(id=spec_id, projectId=pid, kind='image', purpose='generation', prompt='Use these sources'),
        item=dict(id=uuid4(), projectId=pid, kind='image',
            binding=dict(role='generation', objectRef=dict(id=spec_id))),
        references=references,
    ))
    arguments = dict(commandId=uuid4(), projectId=pid, **(
        dict(type='creation.batch', payload=dict(operations=[operation])) if batched else operation
    ))
    command = parse_command(arguments)
    receipt = store.execute(command, session=session)
    assert receipt.status == 'applied', receipt.issues
    before = store.snapshot(pid)
    assert [ref.order for ref in before.references] == [7, 0]
    if legacy:
        path = project_dir(store, pid) / 'commits' / f'{command.commandId}.json'
        record = json.loads(path.read_text(encoding='utf-8'))
        record['receipt']['inputFingerprint'] = digest(command)
        path.write_text(json.dumps(record), encoding='utf-8')
        receipt = receipt.model_copy(update={'inputFingerprint': digest(command)})

    store = CreationProjects(LocalProjects(store.local.repository))
    del references[1]['order']
    omitted = parse_command(arguments)
    retry = parse_command(omitted.model_dump(mode='json'))
    if legacy:
        assert store.execute(retry) == receipt
        references[1]['order'] = 1
        retry = parse_command(arguments)
    with pytest.raises(ProjectError) as conflict:
        store.execute(retry)
    assert conflict.value.code == 'command_conflict'
    assert store.snapshot(pid) == before


@pytest.mark.parametrize('interrupted_at', [None, 'journaled', 'bundle_written'], ids=['saved', 'journal', 'bundle'])
@pytest.mark.parametrize('explicit_zero', [False, True], ids=['omitted', 'explicit-zero'])
@pytest.mark.parametrize('batched', [False, True], ids=['direct', 'batch'])
def test_rejected_generation_preserves_old_reader_and_strict_replay(project, monkeypatch, batched,
                                                                  explicit_zero, interrupted_at):
    store, pid, session = project
    first, _ = text_material(project)
    spec_id, command_id = uuid4(), uuid4()
    references = [
        dict(id=uuid4(), projectId=pid, targetSpecId=spec_id, order=7,
            binding='follow_current', source=dict(id=first.id)),
        dict(id=uuid4(), projectId=pid, targetSpecId=spec_id,
            binding='follow_current', source=dict(id=uuid4())),
    ]
    if explicit_zero:
        references[1]['order'] = 0
    operation = dict(type='canvas.createGeneration', payload=dict(
        spec=dict(id=spec_id, projectId=pid, kind='image', purpose='generation', prompt='Use both sources'),
        item=dict(id=uuid4(), projectId=pid, kind='image',
            binding=dict(role='generation', objectRef=dict(id=spec_id))),
        references=references,
    ))
    arguments = dict(commandId=command_id, projectId=pid, **(
        dict(type='creation.batch', payload=dict(operations=[operation])) if batched else operation
    ))
    command = parse_command(arguments)
    before = store.snapshot(pid)
    if interrupted_at is None:
        receipt = store.execute(command, session=session)
    else:
        def interrupt(stage):
            if stage == interrupted_at:
                raise OSError('interrupted publication')
        monkeypatch.setattr(store, '_checkpoint', interrupt)
        with pytest.raises(OSError, match='interrupted publication'):
            store.execute(command, session=session)
        journal = json.loads((store.intents / f'{pid}.json').read_text(encoding='utf-8'))
        assert journal['schemaVersion'] == 2
        assert 'schemaVersion' not in journal['record']
        store = CreationProjects(LocalProjects(store.local.repository))
        receipt = store.receipt(pid, command_id)
    assert receipt.status == 'rejected' and receipt.issues[0].code == 'missing_object'
    assert receipt.eventCursor == before.eventCursor and not receipt.jobIds
    assert store.snapshot(pid) == before

    file = project_dir(store, pid) / 'commits' / f'{command_id}.json'
    record = json.loads(file.read_text(encoding='utf-8'))
    assert 'schemaVersion' not in record
    assert receipt.inputFingerprint == digest(parse_command(record['command']), context={'reference_order': 'legacy'})
    stored = record['command']['payload']
    if batched:
        stored = stored['operations'][0]['payload']
    assert [ref['order'] for ref in stored['references']] == [7, 0 if explicit_zero else 1]

    reloaded = CreationProjects(LocalProjects(store.local.repository))
    assert reloaded.execute(command) == receipt
    if explicit_zero:
        del references[1]['order']
    else:
        references[1]['order'] = 0
    with pytest.raises(ProjectError) as conflict:
        reloaded.execute(parse_command(arguments))
    assert conflict.value.code == 'command_conflict'
    assert reloaded.snapshot(pid) == before

    del stored['references'][1]['order']
    with pytest.raises(ValidationError, match='Commit identity is inconsistent'):
        CommitRecord.model_validate(record)


def test_canvas_item_status_is_scoped_and_read_only(project):
    store, pid, session = project
    item, _ = text_material(project)
    before = store.snapshot(pid)
    canvas = CreationCanvas(store)
    result = canvas.item_status(pid, item.id)
    assert result['item']['id'] == str(item.id)
    assert result['status'] == 'idle'
    assert result['asset']['id'] == str(item.binding.objectRef.assetId)
    assert store.snapshot(pid) == before
    from opendirector.domain.projects import ProjectError
    with pytest.raises(ProjectError, match='当前工程'):
        canvas.item_status(pid, uuid4())


def every_tick_commits(store, monkeypatch):
    """Model a project that receives a new commit before every poll tick."""
    snapshot = store.snapshot
    monkeypatch.setattr(store, 'snapshot_if_changed', lambda project_id, head: (uuid4(), snapshot(project_id)))


def test_canvas_item_wait_returns_on_change_and_timeout(project, monkeypatch):
    import asyncio
    store, pid, session = project
    item, _ = media(project)
    canvas = CreationCanvas(store)
    every_tick_commits(store, monkeypatch)
    states = [{'status': 'running', 'revision': 1}, {'status': 'succeeded', 'revision': 2}]
    monkeypatch.setattr(canvas, '_item_view', lambda *args: states.pop(0) if len(states) > 1 else states[0])
    result = asyncio.run(canvas.wait_item_status(pid, item.id, 2))
    assert result['status'] == 'succeeded'
    monkeypatch.setattr(canvas, '_item_view', lambda *args: {'status': 'running'})
    assert asyncio.run(canvas.wait_item_status(pid, item.id, .01)) == {'status': 'running'}


@pytest.mark.parametrize('binding', ['follow_current', 'pinned'])
def test_canvas_reference_sources_create_a_connected_video_node(project, binding):
    store, pid, session = project
    source_item, asset = image_material(project, title='reference')
    source_id = source_item.id
    canvas = CreationCanvas(store)
    before = store.snapshot(pid)
    sources = canvas.item_status(pid, source_id)['referenceSources']
    assert store.snapshot(pid) == before
    spec_id, target_id, ref_id = uuid4(), uuid4(), uuid4()
    source = sources['followCurrent'] if binding == 'follow_current' else sources['pinned']
    receipt = send(store, pid, 'canvas.createGeneration', session=session,
        spec=dict(id=spec_id, projectId=pid, kind='video', purpose='generation', prompt='Animate the reference',
            parameters=dict(durationSeconds=5, videoMode='reference')),
        item=dict(id=target_id, projectId=pid, kind='video',
            binding=dict(role='generation', objectRef=dict(id=spec_id))),
        references=[dict(id=ref_id, projectId=pid, targetSpecId=spec_id, **source)])
    assert receipt.status == 'applied', receipt.issues
    projection = canvas.projection(pid)
    assert projection['edges'] == [dict(referenceId=ref_id, sourceItemId=source_id,
        targetSpecId=spec_id, state='pending')]
    current = store.snapshot(pid)
    assert next(item for item in current.canvasItems if item.id == target_id).visible
    assert not current.jobs
    pinned = current.references[0].source if binding == 'pinned' else None
    assert resolved_inputs(current, spec_id)[0].asset.assetId == asset.id
    assert canvas.item_status(pid, target_id)['referenceSources'] is None
    if pinned is not None:
        assert pinned == asset_ref(asset)


@pytest.mark.parametrize('size', [(600, 600), (600, 900), (900, 600)])
@pytest.mark.parametrize('explicit', [False, True])
def test_material_show_uses_media_ratio_unless_size_authored(project, size, explicit):
    store, pid, session = project
    image = BytesIO()
    Image.new('RGB', size, 'blue').save(image, 'PNG')
    handle = uuid4()
    writer = CreationAssets(store).uploads.begin(pid, handle, session, 'image.png', expected_kind='image')
    writer.write(image.getvalue())
    writer.finish()
    assert send(store, pid, 'asset.import', session=session, uploadHandle=handle,
        name='image.png', expectedKind='image').status == 'applied'
    asset = store.snapshot(pid).assets[-1]
    item_id = uuid4()
    item = dict(id=item_id, projectId=pid, kind='image', binding=dict(role='material', objectRef=asset_ref(asset)))
    if explicit:
        item.update(width=400, height=200)
    assert send(store, pid, 'canvas.show', session=session, item=item).status == 'applied'
    saved = next(item for item in store.snapshot(pid).canvasItems if item.id == item_id)
    if explicit:
        assert (saved.width, saved.height) == (400, 200)
    else:
        assert saved.width / saved.height == pytest.approx(size[0] / size[1], abs=.005)
        assert max(saved.width, saved.height) == 352
    reloaded = CreationProjects(LocalProjects(store.local.repository))
    restored = next(item for item in reloaded.snapshot(pid).canvasItems if item.id == item_id)
    assert (restored.width, restored.height) == (saved.width, saved.height)
    assert restored.binding.objectRef == asset_ref(asset)


def test_group_color_is_set_reset_and_validated(project):
    store, pid, session = project
    group_id = uuid4()
    assert send(store, pid, 'canvas.show', session=session,
        item=dict(id=group_id, projectId=pid, kind='group', color='#3e63dd')).status == 'applied'
    group = store.snapshot(pid).canvasItems[-1]
    assert group.color == '#3e63dd'
    assert send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', group)],
        itemId=group.id, color='#30a46c').status == 'applied'
    group = store.snapshot(pid).canvasItems[-1]
    assert group.color == '#30a46c'
    # An empty color restores the default, which is omitted from the item.
    assert send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', group)],
        itemId=group.id, color='').status == 'applied'
    group = store.snapshot(pid).canvasItems[-1]
    assert group.color is None and 'color' not in group.model_dump(mode='json')
    with pytest.raises(ValueError, match='color'):
        send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', group)],
            itemId=group.id, color='blue')


@pytest.mark.parametrize('batched', [False, True])
@pytest.mark.parametrize('explicit', [False, True])
def test_canvas_update_replay_preserves_parent_intent(project, batched, explicit):
    store, pid, session = project
    item, _ = text_material(project)
    payload = dict(itemId=item.id, locked=True)
    if explicit:
        payload['parentId'] = None
    update = dict(type='canvas.update', payload=payload)
    command = dict(type='creation.batch', payload=dict(operations=[update])) if batched else update
    args = dict(projectId=pid, commandId=uuid4(), expectedVersions=[ver('canvas_item', item)], **command)
    receipt = store.execute(parse_command(args), session=session)
    assert receipt.status == 'applied'
    before = store.snapshot(pid)
    reopened = CreationProjects(LocalProjects(store.local.repository))
    assert reopened.execute(parse_command(args)) == receipt
    if explicit:
        del payload['parentId']
    else:
        payload['parentId'] = None
    with pytest.raises(ProjectError) as conflict:
        reopened.execute(parse_command(args))
    assert conflict.value.code == 'command_conflict'
    assert reopened.snapshot(pid) == before


def test_canvas_update_without_color_keeps_its_historical_fingerprint():
    # Commands recorded before the color field existed must hash the same, or
    # history validation rejects every project containing a canvas.update.
    item_id = str(uuid4())
    base = dict(commandId=str(uuid4()), projectId=str(uuid4()), type='canvas.update',
        expectedVersions=[dict(objectType='canvas_item', id=item_id, revision=1)])
    legacy = dict(itemId=item_id, title=None, width=None, height=336.0, zIndex=None, locked=None, parentId=None)
    command = parse_command(dict(base, payload=legacy))
    # The fingerprint hashes this dump, so it must equal the pre-color payload exactly.
    assert command.model_dump(mode='json')['payload'] == legacy
    assert parse_command(dict(base, payload=dict(legacy, color=''))).model_dump(mode='json')['payload']['color'] == ''


def seed_jobs(project, count, statuses=('queued',)):
    """Commit real job records without any provider call."""
    from opendirector.domain.creation.generation import ImageGenerationSpec, InputSnapshot, Job
    from opendirector.domain.creation.models import ModelSnapshot
    from opendirector.domain.creation.project import ProjectSnapshot
    store, pid, session = project
    model_id, spec_id = uuid4(), uuid4()
    spec = ImageGenerationSpec(id=spec_id, projectId=pid, kind='image', purpose='generation', modelConfigId=model_id, prompt='A mountain')
    model = ModelSnapshot(modelConfigId=model_id, kind='image', modelId='demo', url='https://model.test/v1', protocol='openai', connectionType='api')
    snapshot = InputSnapshot(spec=spec, model=model)
    jobs = [Job(id=uuid4(), projectId=pid, inputSnapshot=snapshot, inputFingerprint=snapshot.fingerprint(),
                execution=dict(kind='image', size='2K'), status=statuses[index % len(statuses)]) for index in range(count)]
    seed = parse_command(dict(commandId=uuid4(), projectId=pid, type='generationSpec.create', expectedVersions=[], payload={'spec': spec}))

    def transform(before):
        data = before.model_dump()
        data['generationSpecs'] = [spec]
        data['jobs'] = jobs
        return ProjectSnapshot.model_validate(data)
    store.commit(seed, transform, session=session)
    return jobs


def test_job_status_answers_every_job_from_one_snapshot(project, monkeypatch):
    store, pid, _ = project
    jobs = seed_jobs(project, 12)
    canvas = CreationCanvas(store)
    reads = []
    snapshot = store.snapshot

    def counted(project_id):
        reads.append(project_id)
        return snapshot(project_id)
    monkeypatch.setattr(store, 'snapshot', counted)
    result = canvas.job_states(pid, tuple(job.id for job in jobs))
    assert len(reads) == 1
    assert len(result['jobs']) == 12
    assert result['terminal'] is False
    assert [job['status'] for job in result['jobs']] == ['queued'] * 12
    assert len(canvas.job_states(pid)['jobs']) == 12
    assert len(reads) == 2
    from opendirector.domain.creation.validation import ContractError
    with pytest.raises(ContractError) as error:
        canvas.job_states(pid, (uuid4(),))
    assert error.value.issue.code == 'missing_object'


def test_job_status_omits_settled_jobs_and_reports_missing_ones(project):
    store, pid, _ = project
    jobs = seed_jobs(project, 3, statuses=('queued', 'cancelled'))
    canvas = CreationCanvas(store)
    assert [job['status'] for job in canvas.job_states(pid)['jobs']] == ['queued', 'queued']
    settled = [job for job in jobs if job.status == 'cancelled']
    assert canvas.job_states(pid, (settled[0].id,))['terminal'] is True


def test_wait_jobs_returns_on_any_or_all_and_stops_at_the_timeout(project, monkeypatch):
    import asyncio
    store, pid, _ = project
    jobs = seed_jobs(project, 2)
    canvas = CreationCanvas(store)
    every_tick_commits(store, monkeypatch)
    windows = [{'jobs': [{'status': 'running'}, {'status': 'queued'}], 'terminal': False},
               {'jobs': [{'status': 'succeeded'}, {'status': 'queued'}], 'terminal': False},
               {'jobs': [{'status': 'succeeded'}, {'status': 'running'}], 'terminal': False}]
    monkeypatch.setattr(canvas, '_job_views', lambda *args: windows[0])
    assert asyncio.run(canvas.wait_jobs(pid, (), 0.01, 'all'))['terminal'] is False
    calls = []

    def sequence(*args):
        calls.append(1)
        return windows[min(len(calls) - 1, len(windows) - 1)]
    monkeypatch.setattr(canvas, '_job_views', sequence)
    any_result = asyncio.run(canvas.wait_jobs(pid, (), 5, 'any'))
    assert any_result['jobs'][0]['status'] == 'succeeded'
    assert len(calls) == 2


def test_wait_jobs_holds_the_group_it_started_with(project, monkeypatch):
    """A job that settles while we wait is still reported, with its failure."""
    import asyncio
    store, pid, _ = project
    jobs = seed_jobs(project, 2)
    canvas = CreationCanvas(store)
    every_tick_commits(store, monkeypatch)
    seen = []

    def states(snapshot, object_ids=()):
        seen.append(tuple(object_ids))
        settled = len(seen) > 1
        return {'jobs': [{'id': str(job.id), 'status': 'failed' if settled and index else 'queued',
                          'errorDetails': {'category': 'provider'} if settled and index else None}
                         for index, job in enumerate(jobs)], 'terminal': settled}

    monkeypatch.setattr(canvas, '_job_views', states)
    result = asyncio.run(canvas.wait_jobs(pid, (), 5, 'all'))
    assert seen[0] == tuple(job.id for job in jobs)
    assert seen[1] == seen[0]
    assert [job['status'] for job in result['jobs']] == ['queued', 'failed']
    assert result['jobs'][1]['errorDetails'] == {'category': 'provider'}
    assert result['terminal'] is True


def test_job_status_includes_delivery_from_the_same_snapshot():
    from types import SimpleNamespace
    from test_creation_contracts import project_example
    snapshot = project_example()
    canvas = CreationCanvas(SimpleNamespace(snapshot=lambda _: snapshot))
    view = canvas.job_states(snapshot.project.id, (snapshot.jobs[0].id,))['jobs'][0]
    assert view['status'] == 'succeeded'
    assert view['delivery']['asset'] == view['asset']
    assert view['delivery']['adopted'] is True
    assert [item['id'] for item in view['delivery']['canvasItems']] == [str(snapshot.canvasItems[-3].id)]
    assert 'Inspect this existing asset directly' in view['delivery']['guidance']


def test_open_text_contents_isolate_one_unreadable_body(project):
    store, pid, _ = project
    _, readable = text_material(project, title='Readable', text='\ufeffkept')
    _, broken = text_material(project, title='Broken', text='lost')
    (project_dir(store, pid) / 'assets' / str(broken.id)).write_text('changed')
    assert CreationCanvas(store).text_contents(store.snapshot(pid)) == {str(readable.id): 'kept'}


def test_canvas_placement_persists_nested_coordinates_and_preserves_position_on_reparent(project):
    store, pid, session = project
    parent_id, nested_id, child_id, legacy_id, generation_id, spec_id = [uuid4() for _ in range(6)]

    def show(item_id, x, y, *, parent=None, space=None):
        payload = dict(item=dict(id=item_id, projectId=pid, kind='group',
                                 parentId=parent, position=dict(x=x, y=y)))
        if space:
            payload['positionSpace'] = space
        return dict(type='canvas.show', payload=payload)

    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='creation.batch', payload=dict(operations=[
        show(parent_id, 1600, 620),
        show(nested_id, 1620, 650, parent=parent_id, space='canvas'),
        show(child_id, 1650, 700, parent=nested_id, space='canvas'),
        show(legacy_id, 24, 40, parent=parent_id, space='parent'),
        dict(type='canvas.createGeneration', payload=dict(positionSpace='canvas',
            spec=dict(id=spec_id, projectId=pid, kind='image', purpose='generation'),
            item=dict(id=generation_id, projectId=pid, kind='image', parentId=parent_id, position=dict(x=1650, y=700),
                      binding=dict(role='generation', objectRef=dict(id=spec_id))))),
    ])))
    created = store.execute(command, session=session, source='agent')
    assert created.status == 'applied', created
    placements = {entry.itemId: entry for entry in created.canvasPlacements}
    assert placements[generation_id].position.model_dump() == dict(x=50, y=80)
    assert placements[child_id].position.model_dump() == dict(x=30, y=50)
    assert placements[child_id].canvasPosition.model_dump() == dict(x=1650, y=700)
    reloaded = CreationProjects(LocalProjects(store.local.repository))
    assert reloaded.execute(command, session=session, source='agent') == created

    def items():
        return {item.id: item for item in reloaded.snapshot(pid).canvasItems}

    assert items()[legacy_id].position.model_dump() == dict(x=24, y=40)
    assert items()[generation_id].binding.objectRef.id == spec_id
    for target, position in [(parent_id, dict(x=50, y=80)), (None, dict(x=1650, y=700))]:
        child = items()[child_id]
        receipt = send(reloaded, pid, 'canvas.update', session=session, versions=[ver('canvas_item', child)],
                       itemId=child_id, parentId=target, preserveCanvasPosition=True)
        assert receipt.status == 'applied', receipt
        placed, = receipt.canvasPlacements
        assert placed.parentId == target
        assert placed.canvasPosition.model_dump() == dict(x=1650, y=700)
        assert items()[child_id].position.model_dump() == position

    receipt = send(reloaded, pid, 'canvas.update', session=session, versions=[ver('canvas_item', items()[child_id])],
                   itemId=child_id, parentId=nested_id, positionSpace='canvas', position=dict(x=1640, y=690))
    assert receipt.status == 'applied', receipt
    assert items()[child_id].position.model_dump() == dict(x=20, y=40)

    # A move may name the child before its parent. Both targets describe the final geometry.
    receipt = send(reloaded, pid, 'canvas.move', session=session,
                   versions=[ver('canvas_item', items()[key]) for key in (child_id, parent_id, nested_id)], items=[
        dict(itemId=child_id, positionSpace='canvas', position=dict(x=2100, y=450)),
        dict(itemId=nested_id, position=dict(x=30, y=20)),
        dict(itemId=parent_id, positionSpace='canvas', position=dict(x=2000, y=400)),
    ])
    assert receipt.status == 'applied', receipt
    assert receipt.canvasPlacements[0].canvasPosition.model_dump() == dict(x=2100, y=450)
    assert items()[child_id].position.model_dump() == dict(x=70, y=30)


@pytest.mark.parametrize('fault', ['missing_parent', 'locked_parent', 'locked_reparent', 'cycle', 'stale_version'])
def test_canvas_placement_rejects_entire_batch(project, fault):
    store, pid, session = project
    root_id, child_id, unrelated_id = uuid4(), uuid4(), uuid4()
    assert send(store, pid, 'creation.batch', session=session, operations=[
        dict(type='canvas.show', payload=dict(item=dict(id=root_id, projectId=pid, kind='group'))),
        dict(type='canvas.show', payload=dict(positionSpace='parent', item=dict(id=child_id, projectId=pid, kind='group',
                                                       parentId=root_id, locked=fault in {'locked_parent', 'locked_reparent'}))),
    ]).status == 'applied'
    before = store.snapshot(pid)
    root = before.canvasItems[0]
    reparent_id = root_id if fault == 'cycle' else unrelated_id
    bad_operation = (dict(type='canvas.update', payload=dict(itemId=reparent_id, parentId=child_id,
                                                            preserveCanvasPosition=True))
                     if fault in {'cycle', 'locked_reparent'} else
                     dict(type='canvas.show', payload=dict(positionSpace='canvas',
                         item=dict(id=uuid4(), projectId=pid, kind='group',
                                   parentId=uuid4() if fault == 'missing_parent' else child_id))))
    receipt = send(store, pid, 'creation.batch', session=session,
                   versions=[{**ver('canvas_item', root), 'revision': root.revision + 1}]
                   if fault == 'stale_version' else [ver('canvas_item', root)], operations=[
        dict(type='canvas.show', payload=dict(item=dict(id=unrelated_id, projectId=pid, kind='group'))),
        bad_operation,
    ])
    assert receipt.status == 'rejected', receipt
    assert receipt.issues[0].code == {
        'missing_parent': 'missing_object', 'locked_parent': 'role_restricted',
        'locked_reparent': 'role_restricted', 'cycle': 'invalid_input', 'stale_version': 'revision_conflict',
    }[fault]
    assert not receipt.canvasPlacements
    assert store.snapshot(pid) == before


def test_group_creation_rejects_unlabeled_canvas_coordinates(project):
    store, pid, session = project
    group_id, child_id = uuid4(), uuid4()
    parent = dict(id=group_id, projectId=pid, kind='group', position=dict(x=200, y=620),
                  width=1900, height=520)
    child = dict(id=child_id, projectId=pid, kind='group', parentId=group_id,
                 position=dict(x=560, y=665))

    def submit(space=None):
        payload = dict(item=child)
        if space:
            payload['positionSpace'] = space
        command = parse_command(dict(commandId=uuid4(), projectId=pid, type='creation.batch',
            payload=dict(operations=[
                dict(type='canvas.show', payload=dict(item=parent)),
                dict(type='canvas.show', payload=payload),
            ])))
        return store.execute(command, session=session, source='agent')

    rejected = submit()
    assert rejected.status == 'rejected'
    assert rejected.issues[0].code == 'canvas_position_space_required'
    assert store.snapshot(pid).canvasItems == ()
    original_position = child['position']
    child['position'] = dict(x=24, y=45)
    inside = submit()
    assert inside.status == 'rejected'
    assert inside.issues[0].code == 'canvas_position_space_required'
    assert store.snapshot(pid).canvasItems == ()
    child['position'] = original_position
    applied = submit('canvas')
    assert applied.status == 'applied'
    placed, = applied.canvasPlacements
    assert placed.position.model_dump() == dict(x=360, y=45)
    assert placed.canvasPosition.model_dump() == dict(x=560, y=665)


def settle(store, project_id, job_id, status):
    """Commit a terminal state the way a generation checkpoint does."""
    from opendirector.domain.creation.generation import Job
    from opendirector.domain.generation import GenerationFailure
    job = next(item for item in store.snapshot(project_id).jobs if item.id == job_id)
    changes = {'status': status, 'recovery': 'review' if status == 'interrupted' else 'retry'}
    if status == 'failed':
        changes['errorDetails'] = GenerationFailure(category='provider', stage='poll', message='provider error',
                                                    suggestion='check the provider').model_dump(mode='json')
    updated = Job.model_validate({**job.model_dump(), **changes, 'revision': job.revision + 1})
    command = parse_command(dict(commandId=uuid4(), projectId=project_id, type='job.checkpoint',
        expectedVersions=[dict(objectType='job', id=job.id, revision=job.revision)], payload=dict(job=updated)))
    receipt = store.commit(command, lambda current: current.model_copy(update={
        'jobs': tuple(updated if item.id == job.id else item for item in current.jobs)}), source='background')
    assert receipt.status == 'applied'


def gated_reads(store, monkeypatch):
    """Count gated reads, the snapshot copies among them and the catalog-lock
    acquisitions each of them makes (writers and checks are not counted).
    locksOfSnapshot is what one snapshot() read takes in the same state."""
    import threading
    reads = {'calls': 0, 'copies': 0, 'locksPerRead': []}
    gated, transaction = store.snapshot_if_changed, store.local.transaction
    inside = threading.local()

    def counted(project_id, head):
        reads['calls'] += 1
        inside.locks = 0
        try:
            value = gated(project_id, head)
        finally:
            reads['locksPerRead'].append(inside.locks)
            inside.locks = None
        reads['copies'] += value[1] is not None
        return value

    def locked():
        if getattr(inside, 'locks', None) is not None:
            inside.locks += 1
        return transaction()
    monkeypatch.setattr(store, 'snapshot_if_changed', counted)
    monkeypatch.setattr(store.local, 'transaction', locked)
    inside.locks = 0
    store.snapshot(store.list_projects()['projects'][0]['id'])
    reads['locksOfSnapshot'] = inside.locks
    inside.locks = None
    return reads


def later(seconds, action):
    import threading
    thread = threading.Timer(seconds, action)
    thread.start()
    return thread


def test_wait_copies_the_snapshot_once_while_nothing_is_committed(project, monkeypatch):
    import asyncio
    store, pid, _ = project
    jobs = seed_jobs(project, 2)
    canvas = CreationCanvas(store)
    reads = gated_reads(store, monkeypatch)
    result = asyncio.run(canvas.wait_jobs(pid, tuple(job.id for job in jobs), 1.2, 'all'))
    assert reads['calls'] >= 3 and reads['copies'] == 1
    assert set(reads['locksPerRead']) == {reads['locksOfSnapshot']}
    assert result['terminal'] is False
    assert result == canvas.job_states(pid, tuple(job.id for job in jobs))


@pytest.mark.parametrize('status', ['failed', 'cancelled', 'interrupted'])
def test_wait_reports_a_terminal_state_committed_during_the_wait(project, monkeypatch, status):
    import asyncio
    import time
    store, pid, _ = project
    jobs = seed_jobs(project, 2)
    canvas = CreationCanvas(store)
    reads = gated_reads(store, monkeypatch)
    timer = later(0.3, lambda: settle(store, pid, jobs[1].id, status))
    started = time.monotonic()
    result = asyncio.run(canvas.wait_jobs(pid, (jobs[1].id,), 5, 'all'))
    timer.join()
    assert time.monotonic() - started < 2
    assert result == canvas.job_states(pid, (jobs[1].id,))
    assert result['terminal'] is True and result['jobs'][0]['status'] == status
    if status == 'failed':
        assert result['jobs'][0]['errorDetails']['message'] == 'provider error'
    assert reads['copies'] == 2 and set(reads['locksPerRead']) == {reads['locksOfSnapshot']}


def test_wait_rereads_after_an_unrelated_commit_and_keeps_waiting(project, monkeypatch):
    import asyncio
    store, pid, session = project
    jobs = seed_jobs(project, 1)
    canvas = CreationCanvas(store)
    reads = gated_reads(store, monkeypatch)
    timer = later(0.3, lambda: send(store, pid, 'asset.writeText', session=session, name='note.md', text='x'))
    result = asyncio.run(canvas.wait_jobs(pid, (jobs[0].id,), 1.5, 'all'))
    timer.join()
    assert result['terminal'] is False and result['jobs'][0]['status'] == 'queued'
    assert reads['copies'] == 2 and set(reads['locksPerRead']) == {reads['locksOfSnapshot']}


def test_wait_sees_a_commit_from_another_store_on_the_same_workspace(project):
    """Another process commits through its own catalog view; the manifest is reread every tick."""
    import asyncio
    store, pid, _ = project
    jobs = seed_jobs(project, 1)
    canvas = CreationCanvas(store)
    other = CreationProjects(LocalProjects(store.local.repository))
    timer = later(0.3, lambda: settle(other, pid, jobs[0].id, 'failed'))
    result = asyncio.run(canvas.wait_jobs(pid, (jobs[0].id,), 5, 'all'))
    timer.join()
    assert result['terminal'] is True and result['jobs'][0]['status'] == 'failed'


def test_wait_answers_after_the_catalog_lock_is_released(project):
    import asyncio
    import threading
    import time
    store, pid, _ = project
    jobs = seed_jobs(project, 1)
    canvas = CreationCanvas(store)
    held, release = threading.Event(), threading.Event()

    def hold():
        with store.local.transaction():
            held.set()
            release.wait(5)
    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(5)
    timer = later(1.0, release.set)
    started = time.monotonic()
    result = asyncio.run(canvas.wait_jobs(pid, (jobs[0].id,), 0, 'all'))
    holder.join()
    timer.join()
    assert time.monotonic() - started >= 0.9
    assert result == canvas.job_states(pid, (jobs[0].id,))


def test_wait_rebuilds_delivery_from_the_snapshot_that_moved_the_head():
    import asyncio
    from types import SimpleNamespace
    from test_creation_contracts import project_example
    succeeded = project_example()
    job = succeeded.jobs[0]
    running = succeeded.model_copy(update={'jobs': (job.model_copy(update={'status': 'running'}), *succeeded.jobs[1:])})
    answers = iter([('a', running), ('a', None), ('b', succeeded)])
    heads = []

    def snapshot_if_changed(project_id, head):
        heads.append(head)
        return next(answers)
    canvas = CreationCanvas(SimpleNamespace(snapshot_if_changed=snapshot_if_changed))
    result = asyncio.run(canvas.wait_jobs(succeeded.project.id, (job.id,), 5, 'all'))
    assert heads == [None, 'a', 'a']
    assert result == canvas._job_views(succeeded, (job.id,))
    assert result['jobs'][0]['delivery']['adopted'] is True


def test_canvas_status_wait_copies_once_and_returns_on_a_commit(project, monkeypatch):
    import asyncio
    store, pid, session = project
    jobs = seed_jobs(project, 1)
    item_id = uuid4()
    assert send(store, pid, 'canvas.show', session=session, item=dict(id=item_id, projectId=pid, kind='image',
        binding=dict(role='generation', objectRef=dict(id=jobs[0].inputSnapshot.spec.id)))).status == 'applied'
    canvas = CreationCanvas(store)
    reads = gated_reads(store, monkeypatch)
    idle = asyncio.run(canvas.wait_item_status(pid, item_id, 1.2))
    assert idle == canvas.item_status(pid, item_id) and idle['status'] == 'queued'
    assert reads['copies'] == 1 and reads['calls'] >= 3 and set(reads['locksPerRead']) == {reads['locksOfSnapshot']}
    timer = later(0.3, lambda: settle(store, pid, jobs[0].id, 'failed'))
    changed = asyncio.run(canvas.wait_item_status(pid, item_id, 5))
    timer.join()
    assert changed['status'] == 'failed' and changed == canvas.item_status(pid, item_id)


@pytest.mark.parametrize('kind', ['image', 'video'])
@pytest.mark.parametrize('position', [dict(x=24, y=45), dict(x=560, y=665)])
def test_grouped_generation_requires_coordinate_space_and_reopens(project, kind, position):
    store, pid, session = project
    group_id, item_id, spec_id = uuid4(), uuid4(), uuid4()
    assert send(store, pid, 'canvas.show', session=session, item=dict(
        id=group_id, projectId=pid, kind='group', position=dict(x=200, y=620))).status == 'applied'
    before = store.snapshot(pid)
    payload = dict(spec=dict(id=spec_id, projectId=pid, kind=kind, purpose='generation'),
        item=dict(id=item_id, projectId=pid, kind=kind, parentId=group_id, position=position,
                  binding=dict(role='generation', objectRef=dict(id=spec_id))))
    rejected = send(store, pid, 'canvas.createGeneration', session=session, **payload)
    assert rejected.status == 'rejected'
    assert rejected.issues[0].code == 'canvas_position_space_required'
    assert store.snapshot(pid) == before
    receipt = send(store, pid, 'canvas.createGeneration', session=session, positionSpace='parent', **payload)
    assert receipt.status == 'applied', receipt
    reopened = CreationProjects(LocalProjects(store.local.repository)).snapshot(pid)
    item = next(item for item in reopened.canvasItems if item.id == item_id)
    assert item.position.model_dump() == position
    assert item.parentId == group_id
    assert item.binding.objectRef.id == spec_id
    assert next(spec for spec in reopened.generationSpecs if spec.id == spec_id).kind == kind

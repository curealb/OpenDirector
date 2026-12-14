import asyncio
import os
from uuid import uuid4

import pytest

from capabilities import requires_posix

from opendirector.agent.context import RunContext
from opendirector.agent.gateway import ToolGateway, ToolResult
from opendirector.agent.tools import AgentTools
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs


pytestmark = pytest.mark.cpu


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def test_tool_events_preserve_concrete_capability_error_codes():
    text = '最多支持 4 张图片，当前为 5 张。'
    result = ToolResult(value={'error': text, 'code': 'image_input_count'}, error=text)
    assert result.event('image.edit')['code'] == 'image_input_count'
    receipt = ToolResult(value={'status': 'rejected', 'issues': [
        {'code': 'capability_unavailable', 'message': '该模型不支持文字回复。'}]}, error='该模型不支持文字回复。')
    assert receipt.event('generation.submit')['code'] == 'capability_unavailable'
    assert receipt.event('generation.submit')['error'] == '该模型不支持文字回复。'


def test_tool_event_preserves_nested_import_receipt_issue():
    result = ToolResult(value={'status': 'rejected', 'receipt': {'issues': [
        {'code': 'timeline_font_coverage', 'message': 'Missing glyphs'}]}}, error='Missing glyphs')
    assert result.event('timeline.import_package')['code'] == 'timeline_font_coverage'
    result.value['receipt']['issues'].append({'code': 'timeline_asset_missing', 'message': 'Missing asset'})
    assert 'code' not in result.event('timeline.import_package')


@pytest.fixture
def gateway(tmp_path):
    projects = CreationProjects(LocalProjects(tmp_path))
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    run = RunContext(runtime='codex', project_id=uuid4(), turn_id=uuid4(), session=str(uuid4()),
        directory=tmp_path, config=None, messages=[], selected_skills=[])
    return ToolGateway(business, run)


@pytest.mark.anyio
async def test_agent_creates_two_prompt_references_with_omitted_orders(gateway):
    projects, run = gateway.business.projects, gateway.run
    project_id = str(run.project_id)
    projects.execute(parse_command(dict(type='project.create', projectId=project_id,
        commandId=uuid4(), payload={'name': 'Atomic references'})))
    projects.open(run.project_id, run.session)

    async def command(call_id, kind, payload):
        return await gateway.call(call_id, 'execute_command', {'type': kind, 'payload': payload})

    sources = []
    for name in ('Character', 'Setting'):
        written = await command(name, 'asset.writeText', {'name': f'{name}.md', 'text': name})
        assert not written.error, written.value
        asset = projects.snapshot(run.project_id).assets[-1]
        source_id = str(uuid4())
        shown = await command(f'show-{name}', 'canvas.show', {'item': {
            'id': source_id, 'projectId': project_id, 'kind': 'text', 'title': name,
            'binding': {'role': 'material', 'objectRef': {
                'assetId': str(asset.id), 'revision': asset.revision, 'fingerprint': asset.fingerprint, 'kind': 'text',
            }},
        }})
        assert not shown.error, shown.value
        sources.append(source_id)

    def generation(second_source):
        spec_id, item_id = str(uuid4()), str(uuid4())
        references = [
            {'id': str(uuid4()), 'projectId': project_id, 'targetSpecId': spec_id,
             'binding': 'follow_current', 'source': {'id': source_id}}
            for source_id in (sources[0], second_source)
        ]
        return {
            'spec': {'id': spec_id, 'projectId': project_id, 'kind': 'text', 'purpose': 'generation',
                     'promptContent': [{'type': 'reference', 'referenceId': ref['id']} for ref in references]},
            'item': {'id': item_id, 'projectId': project_id, 'kind': 'text',
                     'binding': {'role': 'generation', 'objectRef': {'id': spec_id}}},
            'references': references,
        }

    payload = generation(sources[1])
    applied = await command('create-with-references', 'canvas.createGeneration', payload)
    assert applied.value['status'] == 'applied', applied.value
    saved = projects.snapshot(run.project_id)
    assert [(str(ref.id), ref.order) for ref in saved.references] == [
        (ref['id'], index) for index, ref in enumerate(payload['references'])
    ]
    assert any(str(item.id) == payload['item']['id'] for item in saved.canvasItems)
    rejected = await command('missing-reference-source', 'canvas.createGeneration', generation(str(uuid4())))
    assert rejected.value['status'] == 'rejected'
    assert rejected.value['issues'][0]['code'] == 'missing_object'
    assert not saved.jobs
    assert projects.snapshot(run.project_id) == saved


@pytest.mark.anyio
async def test_concurrent_replay_executes_once_and_conflicting_input_is_rejected(gateway, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    effects = []
    async def execute(*args):
        entered.set()
        await release.wait()
        effects.append(args[3])
        return {'status': 'applied', 'commandId': args[3]}
    monkeypatch.setattr(gateway.business, 'execute', execute)
    first = asyncio.create_task(gateway.call('same-id', 'read_project', {}))
    await entered.wait()
    replay = asyncio.create_task(gateway.call('same-id', 'read_project', {}))
    conflict = await gateway.call('same-id', 'read', {'path': 'different'})
    assert conflict.error and conflict.error.startswith('工具调用标识被用于不同输入。')
    assert conflict.value['code'] == 'command_conflict'
    assert conflict.event('read')['code'] == 'command_conflict'
    assert 'call ID' in conflict.value['guidance']
    assert 'commandId from the original tool result' in conflict.value['guidance']
    release.set()
    left, right = await asyncio.gather(first, replay)
    assert left.value == right.value == {'status': 'applied', 'commandId': 'same-id', 'modelSelections': {}}
    assert effects == ['same-id']
    await gateway.close()


@pytest.mark.anyio
async def test_non_uuid_native_write_conflict_guides_receipt_lookup_by_original_command_id(tmp_path):
    from opendirector.domain.creation.commands import parse_command
    projects = CreationProjects(LocalProjects(tmp_path))
    project_id = uuid4()
    session = str(uuid4())
    projects.execute(parse_command(dict(commandId=uuid4(), projectId=project_id, type='project.create', payload={'name': 'Native T2'})), source='ui')
    projects.open(project_id, session)
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    run = RunContext(runtime='codex', project_id=project_id, turn_id=uuid4(), session=session,
        directory=tmp_path, config=None, messages=[], selected_skills=[])
    gateway = ToolGateway(business, run)

    call_id = 'native-call-write-1'
    first_args = {'type': 'asset.writeText', 'payload': {'name': 'draft.md', 'text': 'v1'}}
    first = await gateway.call(call_id, 'execute_command', first_args)
    assert first.error is None and first.value['status'] == 'applied'

    changed_args = {'type': 'asset.writeText', 'payload': {'name': 'draft.md', 'text': 'v2'}}
    conflict = await gateway.call(call_id, 'execute_command', changed_args)
    assert conflict.error and conflict.value['code'] == 'command_conflict'
    assert 'receiptCommand' not in conflict.value
    assert 'commandId from the original tool result' in conflict.value['guidance']

    looked_up = await gateway.call('native-lookup-1', 'query', {'type': 'receipt.get', 'objectId': first.value['commandId']})
    assert looked_up.error is None and looked_up.value == first.value
    assert len(projects.snapshot(project_id).assets) == 1
    await gateway.close()


@pytest.mark.anyio
async def test_cli_call_id_conflict_guides_receipt_lookup_without_duplicate_writes(tmp_path):
    from opendirector.domain.creation.commands import parse_command
    projects = CreationProjects(LocalProjects(tmp_path))
    project_id = uuid4()
    session = str(uuid4())
    projects.execute(parse_command(dict(commandId=uuid4(), projectId=project_id, type='project.create', payload={'name': 'T2'})), source='ui')
    projects.open(project_id, session)
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    run = RunContext(runtime='codex', project_id=project_id, turn_id=uuid4(), session=session,
        directory=tmp_path, config=None, messages=[], selected_skills=[])
    gateway = ToolGateway(business, run)

    operation_id = uuid4()
    call_id = f'cli:{operation_id}'
    first_args = {'type': 'asset.writeText', 'payload': {'name': 'original.md', 'text': 'hello'}}
    first = await gateway.call(call_id, 'execute_command', first_args)
    assert first.error is None and first.value['status'] == 'applied'

    replay = await gateway.call(call_id, 'execute_command', first_args)
    assert replay.error is None and replay.value == first.value

    changed_args = {'type': 'asset.writeText', 'payload': {'name': 'modified.md', 'text': 'changed'}}
    conflict = await gateway.call(call_id, 'execute_command', changed_args)
    assert conflict.error and conflict.value['code'] == 'command_conflict'
    assert conflict.event('opendirector asset write-text')['code'] == 'command_conflict'
    assert conflict.value['receiptCommand'] == f'opendirector receipt show {operation_id}'
    assert f'opendirector receipt show {operation_id}' in conflict.value['guidance']

    by_op = await gateway.call('lookup-op', 'query', {'type': 'receipt.get', 'objectId': str(operation_id)})
    assert by_op.error is None and by_op.value == first.value
    by_command = await gateway.call('lookup-cmd', 'query', {'type': 'receipt.get', 'objectId': first.value['commandId']})
    assert by_command.error is None and by_command.value == first.value

    missing = await gateway.call('lookup-missing', 'query', {'type': 'receipt.get', 'objectId': str(uuid4())})
    assert missing.error and missing.value['code'] == 'missing_receipt'
    assert len(projects.snapshot(project_id).assets) == 1
    await gateway.close()


@pytest.mark.anyio
async def test_failed_calls_replay_without_limiting_subsequent_calls(gateway, monkeypatch):
    attempts = []
    async def execute(*args):
        attempts.append(args[3])
        raise ProjectError('Invalid reference')
    monkeypatch.setattr(gateway.business, 'execute', execute)
    first = await gateway.call('0', 'read_project', {})
    assert first.error == 'Invalid reference'
    assert (await gateway.call('0', 'read_project', {})).value == first.value
    for number in range(1, 32):
        assert (await gateway.call(str(number), 'read_project', {})).error == 'Invalid reference'
    assert len(attempts) == 32
    await gateway.close()


@pytest.mark.anyio
async def test_timeline_errors_keep_the_code_at_the_agent_boundary(gateway, monkeypatch):
    async def reject(*args):
        raise ProjectError('Specific diagnostic', code='timeline_font_coverage')
    monkeypatch.setattr(gateway.business, 'execute', reject)
    result = await gateway.call('font-check', 'read_project', {})
    assert result.value == {'error': 'Specific diagnostic', 'code': 'timeline_font_coverage'}
    await gateway.close()


@pytest.mark.anyio
async def test_disconnect_keeps_accepted_operation_and_close_blocks_new_calls(gateway, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    committed = []
    async def execute(*args):
        entered.set()
        await release.wait()
        committed.append('receipt')
        return {'status': 'accepted', 'jobIds': ['job-1']}
    monkeypatch.setattr(gateway.business, 'execute', execute)
    waiter = asyncio.create_task(gateway.call('submit', 'read_project', {}))
    await entered.wait()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    close = asyncio.create_task(gateway.close())
    await asyncio.sleep(0)
    assert (await gateway.call('another', 'read_project', {})).error == '本轮工具入口已关闭。'
    assert not close.done()
    release.set()
    await close
    assert committed == ['receipt']


@pytest.mark.anyio
async def test_rejected_receipt_and_forged_scope_are_consistent(gateway, monkeypatch):
    async def execute(*args):
        return {'status': 'rejected', 'issues': [{'message': 'Revision conflict'}]}
    monkeypatch.setattr(gateway.business, 'execute', execute)
    outcome = await gateway.call('reject', 'read_project', {})
    assert outcome.value['status'] == 'rejected'
    assert outcome.event('read_project') == {'type': 'tool', 'name': 'read_project', 'status': 'failed', 'error': 'Revision conflict'}
    forged = await gateway.call('forged', 'read_project', {'projectId': str(uuid4())})
    assert forged.error == '工具参数缺失或包含未定义字段。'
    await gateway.close()


@pytest.mark.anyio
@requires_posix()
async def test_skill_read_resolves_directory_alias_and_preserves_boundary(gateway, tmp_path):
    skill = tmp_path / 'skills' / 'character-replacement'
    skill.mkdir(parents=True)
    resource = skill / 'SKILL.md'
    resource.write_text('character replacement skill')
    alias = tmp_path / 'skill-alias'
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(skill), str(alias))
    else:
        alias.symlink_to(skill, target_is_directory=True)
    gateway.roots = [alias]

    canonical = await gateway.call('canonical', 'read', {'path': str(resource.resolve())})
    aliased = await gateway.call('alias', 'read', {'path': str(alias / 'SKILL.md')})
    assert canonical.error is None and aliased.error is None
    assert canonical.value == aliased.value == 'character replacement skill'

    outside = tmp_path / 'outside.md'
    outside.write_text('outside skill boundary')
    if os.name == 'nt':
        # Exercise a real reparse-point escape without requiring Windows'
        # symlink privilege. The same resolve-and-contain rule must reject it.
        outside_directory = tmp_path / 'outside-skill'; outside_directory.mkdir()
        (outside_directory / 'outside.md').write_text('outside skill boundary')
        escape = skill / 'escape'
        _winapi.CreateJunction(str(outside_directory), str(escape))
        escape_file = escape / 'outside.md'
    else:
        escape_file = skill / 'escape.md'
        escape_file.symlink_to(outside)
    for call_id, path in [('traversal', alias / '..' / '..' / 'outside.md'),
                          ('symlink', escape_file)]:
        rejected = await gateway.call(call_id, 'read', {'path': str(path)})
        assert rejected.error == '只能读取已发现技能目录内的文本资源。'
    await gateway.close()
    if os.name == 'nt':
        escape.rmdir()
        alias.rmdir()


@pytest.mark.anyio
async def test_canvas_hide_schema_and_field_errors(gateway):
    from opendirector.agent.tools import tools
    item = str(uuid4())
    schema = next(tool['function']['parameters'] for tool in tools()
                  if tool['function']['name'] == 'execute_command')
    assert schema['$defs']['ObjectVersion']['properties']['revision']['type'] == 'integer'
    description = await gateway.call('schema', 'command_schema', {'type': 'canvas.hide'})
    assert 'clear the canvas' in description.value['description']
    bad = await gateway.call('bad', 'execute_command', {'type': 'canvas.hide',
        'payload': {'itemId': item}, 'expectedVersions': [
            {'objectType': 'canvas_item', 'id': item, 'revision': '1'}]})
    assert 'expectedVersions.0.revision' in bad.error
    assert 'integer' in bad.error and 'tagged-union' not in bad.error
    assert set(bad.value) == {'error'}



@pytest.mark.anyio
async def test_clear_canvas_preserves_contents_and_respects_locks(gateway):
    from opendirector.domain.creation.commands import parse_command
    projects, run = gateway.business.projects, gateway.run
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Canvas removal'})))
    projects.open(run.project_id, run.session)
    for index in range(3):
        result = await gateway.call(f'create-{index}', 'execute_command',
            {'type': 'asset.writeText', 'payload': {'name': f'{index}.md', 'text': 'keep'}})
        assert not result.error
    snapshot = await gateway.call('before', 'read_project', {})
    project = snapshot.value['project']
    # Written assets have no canvas projection until explicitly shown.
    for index, asset in enumerate(project['assets']):
        item = {'id': str(uuid4()), 'projectId': str(run.project_id), 'kind': 'text',
            'title': asset['name'], 'position': {'x': index * 100, 'y': 0},
            'locked': index == 2, 'binding': {'role': 'material', 'objectRef': {
                'assetId': asset['id'], 'revision': asset['revision'],
                'fingerprint': asset['fingerprint'], 'kind': 'text'}}}
        shown = await gateway.call(f'show-{index}', 'execute_command',
            {'type': 'canvas.show', 'payload': {'item': item}})
        assert not shown.error, shown
    visible = (await gateway.call('visible', 'read_project', {})).value['project']
    first = visible['canvasItems'][0]
    assert not (await gateway.call('already-hidden', 'execute_command', {'type': 'canvas.hide',
        'payload': {'itemId': first['id']}, 'expectedVersions': [
            {'objectType': 'canvas_item', 'id': first['id'], 'revision': first['revision']}]})).error
    before = (await gateway.call('before-clear', 'read_project', {})).value['project']
    for index, item in enumerate(before['canvasItems']):
        if not item['visible']:
            continue
        if not item['locked']:
            invalid = await gateway.call(f'invalid-{index}', 'execute_command', {'type': 'canvas.hide',
                'payload': {'itemId': item['id']}, 'expectedVersions': [
                    {'objectType': 'canvas_item', 'id': item['id'], 'revision': str(item['revision'])}]})
            assert 'expectedVersions.0.revision' in invalid.error
        hidden = await gateway.call(f'hide-{index}', 'execute_command', {'type': 'canvas.hide',
            'payload': {'itemId': item['id']}, 'expectedVersions': [
                {'objectType': 'canvas_item', 'id': item['id'], 'revision': item['revision']}]})
        assert bool(hidden.error) == item['locked']
    after = (await gateway.call('after', 'read_project', {})).value['project']
    assert [item['visible'] for item in after['canvasItems']] == [False, False, True]
    assert after['canvasItems'][0] == before['canvasItems'][0]
    assert after['assets'] == before['assets']
    assert after['canvasItems'][2] == before['canvasItems'][2]


@pytest.mark.anyio
async def test_batch_schema_and_rejection_preserve_agent_scope(gateway):
    schema = (await gateway.call('schema', 'command_schema', {'type': 'creation.batch', 'path': 'payload.operations'})).value
    choices = schema['items']['branches']
    assert 'canvas.hide' in choices
    assert 'canvas.applyEdit' not in choices
    branch = choices['canvas.hide']
    expanded = (await gateway.call('expand', 'command_schema',
        {'type': 'creation.batch', 'path': branch['path']})).value
    assert expanded['fields']['type']['const'] == 'canvas.hide'
    rejected = await gateway.call('restricted', 'execute_command', {'type': 'creation.batch',
        'payload': {'operations': [{'type': 'canvas.applyEdit', 'payload': {
            'itemId': str(uuid4()), 'source': {'assetId': str(uuid4()), 'revision': 1,
            'fingerprint': 'sha256:' + '0' * 64, 'kind': 'image'}, 'asset': {'assetId': str(uuid4()), 'revision': 1,
            'fingerprint': 'sha256:' + '0' * 64, 'kind': 'image'}, 'editorId': str(uuid4())}}]}})
    assert rejected.error == '批量命令包含未开放的 Agent 操作。'


@pytest.mark.anyio
async def test_agent_batch_returns_persisted_canvas_placement(gateway):
    from opendirector.domain.creation.commands import parse_command

    run = gateway.run
    gateway.business.projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Canvas placement'})))
    gateway.business.projects.open(run.project_id, run.session)
    parent_id, item_id = str(uuid4()), str(uuid4())
    project_id = str(run.project_id)
    placed = await gateway.call('place', 'execute_command', {'type': 'creation.batch', 'payload': {'operations': [
        {'type': 'canvas.show', 'payload': {'item': {
            'id': parent_id, 'projectId': project_id, 'kind': 'group', 'position': {'x': 1600, 'y': 620}}}},
        {'type': 'canvas.show', 'payload': {'positionSpace': 'canvas', 'item': {
            'id': item_id, 'projectId': project_id, 'kind': 'text', 'binding': {'role': 'empty'},
            'parentId': parent_id, 'position': {'x': 1650, 'y': 700}}}},
    ]}})
    assert not placed.error, placed
    assert placed.value['canvasPlacements'] == [{
        'itemId': item_id, 'parentId': parent_id, 'position': {'x': 50, 'y': 80},
        'canvasPosition': {'x': 1650, 'y': 700},
    }]


@pytest.mark.anyio
async def test_batch_hide_is_atomic_and_replayable(gateway):
    from opendirector.domain.creation.commands import parse_command
    run = gateway.run
    gateway.business.projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Batch'})))
    gateway.business.projects.open(run.project_id, run.session)
    ids = [str(uuid4()), str(uuid4())]
    shown = await gateway.call('show', 'execute_command', {'type': 'creation.batch', 'payload': {
        'operations': [{'type': 'canvas.show', 'payload': {'item': {'id': identity,
            'projectId': str(run.project_id), 'kind': 'text', 'position': {'x': 0, 'y': 0},
            'binding': {'role': 'empty'}}}} for identity in ids]}})
    assert not shown.error, shown
    discovered = (await gateway.call('discover', 'read_project', {})).value
    schema = (await gateway.call('batch-schema', 'command_schema', {'type': 'creation.batch'})).value
    assert discovered['commandMetadata']['creation.batch']['description'] == schema['description']
    assert 'atomically' in schema['description']
    assert set(discovered['commandMetadata']) == set(discovered['commands'])
    for kind, metadata in discovered['commandMetadata'].items():
        command_schema = (await gateway.call('schema-' + kind, 'command_schema', {'type': kind})).value
        assert command_schema['description'] == metadata['description']
        assert len(metadata['description']) <= 120
    arguments = {'type': 'creation.batch', 'payload': {'operations': [
        {'type': 'canvas.hide', 'payload': {'itemId': identity}} for identity in ids]},
        'expectedVersions': [{'objectType': 'canvas_item', 'id': identity, 'revision': 1} for identity in ids]}
    stale = {**arguments, 'expectedVersions': [*arguments['expectedVersions'][:-1],
        {**arguments['expectedVersions'][-1], 'revision': 2}]}
    assert (await gateway.call('stale', 'execute_command', stale)).error
    snapshot = (await gateway.call('unchanged', 'read_project', {})).value['project']
    assert all(item['visible'] for item in snapshot['canvasItems'])
    hidden = await gateway.call('hide', 'execute_command', arguments)
    assert not hidden.error, hidden
    assert (await gateway.call('hide', 'execute_command', arguments)).value == hidden.value
    snapshot = (await gateway.call('hidden', 'read_project', {})).value['project']
    assert all(not item['visible'] and item['revision'] == 2 for item in snapshot['canvasItems'])


@pytest.mark.anyio
async def test_selected_models_are_turn_context_not_global_state(gateway, monkeypatch):
    selected = str(uuid4())
    from dataclasses import replace
    run = replace(gateway.run, model_selections={'image': selected})
    gateway = ToolGateway(gateway.business, run)
    run.model_selections['image'] = 'changed'
    async def read(*args):
        return {'project': {}, 'models': []}
    monkeypatch.setattr(gateway.business, 'execute', read)
    result = await gateway.call('read', 'read_project', {})
    assert result.value['modelSelections'] == {'image': selected}



@pytest.mark.anyio
@pytest.mark.parametrize(('kind', 'payload', 'object_type'), [
    ('generation.submit', {'specId': str(uuid4()), 'expectedSpecRevision': 1}, 'generation_spec'),
    ('canvas.hide', {'itemId': str(uuid4())}, 'canvas_item'),
])
async def test_missing_versions_identify_target(gateway, kind, payload, object_type):
    result = await gateway.call('missing', 'execute_command', {'type': kind, 'payload': payload})
    identity = payload.get('specId', payload.get('itemId'))
    assert f'{object_type}:{identity}' in result.error
    assert 'expectedVersions' in result.error
    assert result.value['code'] == 'version_required'


@pytest.mark.anyio
async def test_submit_names_every_missing_version_with_its_code(gateway):
    spec_id, item_id = uuid4(), uuid4()
    result = await gateway.call('submit', 'execute_command', {'type': 'generation.submit',
        'payload': {'specId': str(spec_id), 'expectedSpecRevision': 2, 'originItemId': str(item_id)}})
    assert result.value['code'] == 'version_required'
    assert f'generation_spec:{spec_id}:2' in result.error and f'canvas_item:{item_id}:REVISION' in result.error


@pytest.mark.anyio
async def test_model_preferences_do_not_add_a_business_veto(gateway):
    from opendirector.domain.creation.commands import parse_command
    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Model preference'})))
    projects.open(run.project_id, run.session)
    gateway.model_selections['image'] = str(uuid4())
    alternative = str(uuid4())
    result = await gateway.call('create', 'execute_command', {'type': 'generationSpec.create',
        'payload': {'spec': {'id': str(uuid4()), 'projectId': str(run.project_id),
            'kind': 'image', 'purpose': 'generation', 'modelConfigId': alternative}}})
    assert not result.error, result
    assert str(projects.snapshot(run.project_id).generationSpecs[0].modelConfigId) == alternative


@pytest.mark.anyio
async def test_close_cancels_a_pending_job_status_wait(gateway, monkeypatch):
    """Stopping a turn must not wait out the poll window the turn asked for."""
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def execute(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(gateway.business, 'execute', execute)
    waiter = asyncio.create_task(gateway.call('poll', 'query', {'type': 'job.status', 'waitSeconds': 300}))
    await entered.wait()
    await asyncio.wait_for(gateway.close(), timeout=1)
    assert cancelled.is_set()
    with pytest.raises(asyncio.CancelledError):
        await waiter


@pytest.mark.anyio
async def test_a_query_argument_shape_that_is_not_read_only_stays_a_tool_error(gateway):
    """The read-only check runs before validation, so it must answer, not raise."""
    from opendirector.agent.gateway import _read_only

    for arguments in ({'type': ['job.status']}, ['job.status'], None, {'objectId': str(uuid4())}):
        assert not _read_only('query', arguments)
    assert _read_only('query', {'type': 'job.status'})
    assert not _read_only('execute_command', {'type': 'job.status'})
    for arguments in ({'type': ['job.status']}, ['job.status']):
        result = await gateway.call('poll', 'query', arguments)
        assert result.error


@pytest.mark.anyio
async def test_close_cancels_pending_canvas_status_wait(gateway, monkeypatch):
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def execute(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(gateway.business, 'execute', execute)
    waiter = asyncio.create_task(gateway.call('status', 'query', {'type': 'canvas.status', 'objectId': str(uuid4()), 'waitSeconds': 30}))
    await entered.wait()
    await asyncio.wait_for(gateway.close(), timeout=1)
    assert cancelled.is_set()
    with pytest.raises(asyncio.CancelledError):
        await waiter


@pytest.mark.anyio
async def test_default_runtime_accepts_cli_command_without_help_state(gateway, monkeypatch):
    from dataclasses import replace

    gateway.run = replace(gateway.run, runtime='default')
    calls = []

    async def execute(*args):
        calls.append(args[4])
        return {'status': 'ok'}

    monkeypatch.setattr(gateway.business, 'execute', execute)
    arguments = {'type': 'canvas.show', 'payload': {}}
    assert not (await gateway.call('first', 'execute_command', arguments)).error
    assert calls == ['execute_command']


@pytest.mark.anyio
async def test_read_only_query_answers_while_a_write_holds_the_execution_slot(gateway, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    async def execute(*args):
        if args[4] == 'query':
            return {'jobs': [], 'terminal': True}
        entered.set()
        await release.wait()
        return {'status': 'accepted'}
    monkeypatch.setattr(gateway.business, 'execute', execute)
    write = asyncio.create_task(gateway.call('submit', 'execute_command', {'type': 'generation.submit', 'payload': {}}))
    await entered.wait()
    queued = asyncio.create_task(gateway.call('submit-again', 'execute_command', {'type': 'generation.submit', 'payload': {}}))
    await asyncio.sleep(0.05)
    assert not queued.done()
    answer = await asyncio.wait_for(gateway.call('poll', 'query', {'type': 'job.status'}), 1)
    assert answer.value['terminal'] is True
    release.set()
    await asyncio.gather(write, queued)
    await gateway.close()


@pytest.mark.parametrize('lease_state', ['expired', 'swept'])
@pytest.mark.parametrize('project_change', ['rename', 'trash'])
@pytest.mark.anyio
async def test_active_turn_recovers_expired_agent_lease_unless_project_moved_or_trashed(tmp_path, lease_state, project_change):
    from opendirector.domain.creation.commands import parse_command
    from opendirector.infrastructure.creation_projects import CreationProjects
    from opendirector.infrastructure.local_projects import LocalProjects
    from opendirector.infrastructure.model_configs import ModelConfigs

    store = LocalProjects(tmp_path / 'repo')
    projects = CreationProjects(store)
    configs = ModelConfigs(store.repository)
    pid = uuid4()
    projects.execute(parse_command({
        'commandId': uuid4(), 'projectId': pid, 'type': 'project.create', 'payload': {'name': 'SleepRecovery'},
    }))
    browser_session = str(uuid4())
    projects.open(pid, browser_session)
    with store.transaction() as db:
        project_dir, _, _ = projects._load(db, pid)
    agent_session = str(uuid4())
    with store.transaction() as db:
        store.start_agent_session(db, pid, project_dir, agent_session)
    store.release(browser_session)

    run = RunContext(
        runtime='default', project_id=pid, turn_id=uuid4(), session=agent_session,
        directory=project_dir, config=None, messages=[{'role': 'user', 'content': 'Long turn'}],
        selected_skills=[],
    )
    gw = ToolGateway(AgentTools(projects, None, configs), run)
    gw.execution_directory = tmp_path / 'work'
    gw.execution_directory.mkdir()

    with store.transaction() as db:
        statement = 'UPDATE sessions SET expires=0 WHERE id=?' if lease_state == 'expired' else 'DELETE FROM sessions WHERE id=?'
        db.execute(statement, (store.agent_session_key(agent_session),))

    spec_id = str(uuid4())
    created = await gw.call('create-after-sleep', 'execute_command', {
        'type': 'generationSpec.create',
        'payload': {'spec': {
            'id': spec_id, 'projectId': str(pid), 'kind': 'image',
            'purpose': 'generation', 'modelConfigId': str(uuid4()),
        }},
    })
    assert created.error is None, created.value
    assert created.value['status'] == 'applied'

    with store.transaction() as db:
        db.execute('DELETE FROM sessions WHERE id=?', (store.agent_session_key(agent_session),))
    proj_rev = projects.snapshot(pid).project.revision
    projects.execute(parse_command({
        'commandId': uuid4(),
        'projectId': pid,
        'type': f'project.{project_change}',
        'expectedVersions': [{'objectType': 'project', 'id': str(pid), 'revision': proj_rev}],
        'payload': {'name': 'RenamedProject'} if project_change == 'rename' else {},
    }))
    assert projects.renew_agent_turn_lease(pid, agent_session, project_dir) is False
    refused = await gw.call('after-move', 'execute_command', {
        'type': 'generationSpec.create',
        'payload': {'spec': {
            'id': str(uuid4()), 'projectId': str(pid), 'kind': 'image',
            'purpose': 'generation', 'modelConfigId': str(uuid4()),
        }},
    })
    assert refused.error is not None
    assert refused.value.get('code') == ('not_found' if project_change == 'trash' else 'session_expired')
    await gw.close()
    assert (await gw.call('closed-turn', 'execute_command', {
        'type': 'generationSpec.create',
        'payload': {'spec': {
            'id': str(uuid4()), 'projectId': str(pid), 'kind': 'image',
            'purpose': 'generation', 'modelConfigId': str(uuid4()),
        }},
    })).error
    with store.transaction() as db:
        assert db.execute('SELECT id FROM sessions WHERE id=?', (store.agent_session_key(agent_session),)).fetchone() is None


@pytest.mark.anyio
async def test_read_only_tools_skip_write_lease_renewal(tmp_path, monkeypatch):
    from opendirector.agent.gateway import _requires_edit_lease
    from opendirector.domain.creation.commands import parse_command
    from opendirector.infrastructure.creation_projects import CreationProjects
    from opendirector.infrastructure.local_projects import LocalProjects
    from opendirector.infrastructure.model_configs import ModelConfigs

    assert _requires_edit_lease('execute_command', {}) is True
    assert _requires_edit_lease('read_project', {}) is False
    assert _requires_edit_lease('motion_render', {'editorId': str(uuid4()), 'path': 'out.mp4'}) is False
    assert _requires_edit_lease('motion_render', {'publishItemId': str(uuid4())}) is True
    assert _requires_edit_lease('audio_transcribe', {}) is True
    for task_tool in ('transcription_task', 'compression_task', 'structure_reference_task', 'blockout_task'):
        assert _requires_edit_lease(task_tool, {'taskId': str(uuid4()), 'action': 'get'}) is False
        assert _requires_edit_lease(task_tool, {'taskId': str(uuid4()), 'action': 'cancel'}) is True
        assert _requires_edit_lease(task_tool, {'taskId': str(uuid4()), 'action': 'publish'}) is True

    store = LocalProjects(tmp_path / 'repo')
    projects = CreationProjects(store)
    configs = ModelConfigs(store.repository)
    pid = uuid4()
    projects.execute(parse_command({
        'commandId': uuid4(), 'projectId': pid, 'type': 'project.create', 'payload': {'name': 'LeaseScope'},
    }))
    browser_session = str(uuid4())
    projects.open(pid, browser_session)
    with store.transaction() as db:
        project_dir, _, _ = projects._load(db, pid)
    agent_session = str(uuid4())
    with store.transaction() as db:
        store.start_agent_session(db, pid, project_dir, agent_session)
    store.release(browser_session)
    run = RunContext(
        runtime='default', project_id=pid, turn_id=uuid4(), session=agent_session,
        directory=project_dir, config=None, messages=[], selected_skills=[],
    )
    gw = ToolGateway(AgentTools(projects, None, configs), run)
    renew_calls = []
    orig = projects.renew_agent_turn_lease

    def spy(*args, **kwargs):
        renew_calls.append((args, kwargs))
        return orig(*args, **kwargs)

    monkeypatch.setattr(projects, 'renew_agent_turn_lease', spy)

    assert (await gw.call('r1', 'read_project', {})).error is None
    assert (await gw.call('r2', 'query', {'type': 'project.get'})).error is None
    assert (await gw.call('r3', 'model_availability', {})).error is None
    assert renew_calls == []

    created = await gw.call('w1', 'execute_command', {
        'type': 'generationSpec.create',
        'payload': {'spec': {
            'id': str(uuid4()), 'projectId': str(pid), 'kind': 'image',
            'purpose': 'generation', 'modelConfigId': str(uuid4()),
        }},
    })
    assert created.error is None, created.value
    assert len(renew_calls) == 1
    assert renew_calls[0][1]['still_active']() is True
    await gw.close()
    assert renew_calls[0][1]['still_active']() is False
    assert projects.renew_agent_turn_lease(pid, agent_session, project_dir, still_active=lambda: False) is False

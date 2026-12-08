import asyncio
import os
from uuid import uuid4

import pytest

from capabilities import requires_posix

from opendirector.agent.context import RunContext
from opendirector.agent.gateway import ToolGateway, ToolResult
from opendirector.agent.tools import AgentTools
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


@pytest.mark.anyio
async def test_schema_validation_failure_releases_call_id_until_valid_command_commits(gateway):
    from opendirector.domain.creation.commands import parse_command

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(
        type='project.create', projectId=run.project_id, commandId=uuid4(), payload={'name': 'Schema retry'},
    )))
    projects.open(run.project_id, run.session)

    op_id = 'cli:' + str(uuid4())
    malformed = await gateway.call(op_id, 'execute_command', {'type': 'canvas.createGeneration', 'payload': {}})
    assert malformed.error is not None and malformed.release_id is True
    assert not projects.snapshot(run.project_id).generationSpecs
    assert op_id not in gateway.calls

    spec_id, item_id = str(uuid4()), str(uuid4())
    valid_args = {
        'type': 'canvas.createGeneration',
        'payload': {
            'spec': {'id': spec_id, 'projectId': str(run.project_id), 'kind': 'image', 'purpose': 'generation'},
            'item': {
                'id': item_id, 'projectId': str(run.project_id), 'kind': 'image',
                'position': {'x': 100, 'y': 100},
                'binding': {'role': 'generation', 'objectRef': {'id': spec_id}},
            },
        },
    }
    created = await gateway.call(op_id, 'execute_command', valid_args)
    assert created.error is None and created.value['status'] == 'applied'
    assert created.release_id is False
    assert (await gateway.call(op_id, 'execute_command', valid_args)).value == created.value
    assert [str(spec.id) for spec in projects.snapshot(run.project_id).generationSpecs] == [spec_id]

    tampered = await gateway.call(op_id, 'execute_command', {
        **valid_args,
        'payload': {**valid_args['payload'], 'spec': {**valid_args['payload']['spec'], 'prompt': 'different'}},
    })
    assert tampered.error and tampered.value['code'] == 'command_conflict'
    assert tampered.value['receiptCommand'] == f'opendirector receipt show {op_id.removeprefix("cli:")}'
    await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('arguments', [None, [], {}, {'path': 7}, {'path': 'unused', 'unknown': True}])
async def test_invalid_tool_arguments_allow_corrected_input_with_same_call_id(gateway, tmp_path, arguments):
    resource = tmp_path / 'resource.md'
    resource.write_text('tool input retry')
    gateway.roots = [tmp_path]

    invalid = await gateway.call('read', 'read', arguments)
    assert invalid.error and invalid.release_id
    assert 'read' not in gateway.calls
    corrected = await gateway.call('read', 'read', {'path': str(resource)})
    assert corrected.error is None and corrected.value == 'tool input retry'
    await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('arguments', [
    {'type': 'canvas_items'}, {'type': 'canvas.status'},
    {'type': 'project.get', 'unknown': True}, {'type': 'project.get', 'projectId': str(uuid4())},
])
async def test_invalid_query_allows_corrected_input_with_same_call_id(gateway, arguments):
    from opendirector.domain.creation.commands import parse_command

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Query retry'})))
    invalid = await gateway.call('query', 'query', arguments)
    assert invalid.error and invalid.release_id
    corrected = await gateway.call('query', 'query', {'type': 'project.get'})
    assert corrected.error is None
    assert corrected.value['project']['id'] == str(run.project_id)
    await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('validation_error', [False, True])
async def test_post_dispatch_failure_recovers_receipt_and_keeps_call_id_bound(gateway, monkeypatch, validation_error):
    from pydantic import TypeAdapter
    from opendirector.domain.creation.commands import parse_command

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Bound failure'})))
    projects.open(run.project_id, run.session)
    execute = projects.execute
    attempts = []

    def fail_after_write(*args, **kwargs):
        attempts.append(args[0].commandId)
        execute(*args, **kwargs)
        if validation_error:
            TypeAdapter(int).validate_python('invalid receipt', strict=True)
        raise ProjectError('Failure after write')

    monkeypatch.setattr(projects, 'execute', fail_after_write)
    spec_id = str(uuid4())
    arguments = {'type': 'generationSpec.create', 'payload': {'spec': {
        'id': spec_id, 'projectId': str(run.project_id), 'kind': 'image', 'purpose': 'generation',
    }}}
    failed = await gateway.call('bound', 'execute_command', arguments)
    assert failed.error is None and failed.value['status'] == 'applied'
    assert not failed.release_id
    assert [str(spec.id) for spec in projects.snapshot(run.project_id).generationSpecs] == [spec_id]
    assert (await gateway.call('bound', 'execute_command', arguments)).value == failed.value
    changed = {'type': 'generationSpec.create', 'payload': {'spec': {
        **arguments['payload']['spec'], 'prompt': 'different',
    }}}
    conflict = await gateway.call('bound', 'execute_command', changed)
    assert conflict.error and conflict.value['code'] == 'command_conflict'
    assert len(attempts) == 1
    await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize(('name', 'parameters', 'tool'), [
    ('video_compress', {'preset': 'preview'}, 'video-compress'),
    ('video_structure_reference', {'resolution': '480P'}, 'video-structure-reference'),
    ('video_blockout', {}, 'video-blockout'),
    ('compression_task', {'action': 'get'}, 'video-compress'),
    ('structure_reference_task', {'action': 'get'}, 'video-structure-reference'),
    ('blockout_task', {'action': 'get'}, 'video-blockout'),
])
async def test_task_tool_input_failure_releases_id_before_service_dispatch(gateway, name, parameters, tool):
    from types import SimpleNamespace

    calls = []

    async def submit(project_id, request, session):
        calls.append(request)
        return {'id': request['id'], 'tool': request['tool'], 'status': 'queued'}

    def get(project_id, task_id):
        calls.append(task_id)
        return {'id': task_id, 'tool': tool, 'status': 'succeeded'}

    gateway.business.generation = SimpleNamespace(tool_tasks=SimpleNamespace(submit=submit, get=get))
    arguments = {'taskId': str(uuid4()), **parameters}
    if name.startswith('video_'):
        arguments['sourceAssetId'] = str(uuid4())
    for field in ('taskId', 'sourceAssetId') if name.startswith('video_') else ('taskId',):
        invalid = await gateway.call('task', name, {**arguments, field: 'invalid-uuid'})
        assert invalid.error and invalid.release_id
        assert 'task' not in gateway.calls and not calls
    accepted = await gateway.call('task', name, arguments)
    assert accepted.error is None and not accepted.release_id
    assert (await gateway.call('task', name, arguments)).value == accepted.value
    conflict = await gateway.call('task', name, {**arguments, 'taskId': str(uuid4())})
    assert conflict.value['code'] == 'command_conflict'
    assert len(calls) == 1
    await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('failure_kind', ['value', 'key', 'validation'])
async def test_task_service_failure_keeps_id_bound(gateway, failure_kind):
    from types import SimpleNamespace
    from pydantic import TypeAdapter

    calls = []

    async def submit(project_id, request, session):
        calls.append(request)
        if failure_kind == 'validation':
            TypeAdapter(int).validate_python('invalid receipt', strict=True)
        raise (ValueError if failure_kind == 'value' else KeyError)('service failure')

    gateway.business.generation = SimpleNamespace(tool_tasks=SimpleNamespace(submit=submit))
    arguments = {'taskId': str(uuid4()), 'sourceAssetId': str(uuid4()), 'preset': 'preview'}
    failed = await gateway.call('task', 'video_compress', arguments)
    assert failed.error and not failed.release_id
    assert (await gateway.call('task', 'video_compress', arguments)).value == failed.value
    conflict = await gateway.call('task', 'video_compress', {**arguments, 'preset': 'small'})
    assert conflict.value['code'] == 'command_conflict'
    assert len(calls) == 1
    await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize(('name', 'arguments'), [
    ('motion_inspect', {'editorId': 'invalid-uuid'}),
    ('motion_inspect', {'editorId': str(uuid4()), 'times': ['invalid']}),
    ('motion_inspect', {'editorId': str(uuid4()), 'frameIndices': ['invalid']}),
    ('motion_inspect', {'editorId': str(uuid4()), 'range': ['invalid', 1]}),
    ('motion_inspect', {'editorId': str(uuid4()), 'count': 'invalid'}),
    ('motion_inspect', {'editorId': str(uuid4()), 'seamAt': 'invalid'}),
    ('motion_render', {'editorId': 'invalid-uuid', 'path': 'render.mp4'}),
    ('motion_render', {'publishItemId': 'invalid-uuid'}),
    ('motion_render', {'operationId': 'invalid-uuid', 'publishItemId': str(uuid4())}),
    ('motion_render', {'editorId': str(uuid4())}),
    ('motion_render', {'path': 'render.mp4'}),
    ('asset_download', {'assetId': 'invalid-uuid', 'revision': 1, 'path': 'original.png'}),
    ('read_project', {'view': 'invalid'}),
    ('read_project', {'itemIds': 'invalid'}),
    ('read_project', {'itemIds': ['invalid-uuid']}),
    ('read_project', {'itemIds': [str(uuid4())] * 2}),
])
async def test_new_tool_input_validation_releases_id(gateway, tmp_path, name, arguments):
    gateway.execution_directory = tmp_path
    invalid = await gateway.call('invalid', name, arguments)
    assert invalid.error and invalid.release_id
    assert 'invalid' not in gateway.calls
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
    for task_tool in ('compression_task', 'structure_reference_task', 'blockout_task'):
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


@pytest.mark.anyio
@pytest.mark.parametrize('arguments', [
    {'name': 'missing-skill'}, {'name': 'motion-director', 'file': '../SKILL.md'},
])
async def test_motion_skill_input_allows_corrected_retry(gateway, arguments):
    invalid = await gateway.call('skill', 'motion_skill_read', arguments)
    assert invalid.error and invalid.release_id
    assert 'skill' not in gateway.calls
    corrected = await gateway.call('skill', 'motion_skill_read', {'name': 'motion-director'})
    assert corrected.error is None and corrected.value['ok'] is True
    conflict = await gateway.call('skill', 'motion_skill_read', arguments)
    assert conflict.value['code'] == 'command_conflict'
    await gateway.close()


@pytest.mark.anyio
async def test_motion_input_retry_preserves_committed_document_and_tracking(gateway, tmp_path, monkeypatch):
    from opendirector.domain.creation.commands import parse_command

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Motion retry'})))
    projects.open(run.project_id, run.session)
    gateway.execution_directory = tmp_path
    renew = projects.renew_agent_turn_lease
    renewed = []

    def renew_lease(*args, **kwargs):
        renewed.append(args)
        return renew(*args, **kwargs)

    monkeypatch.setattr(projects, 'renew_agent_turn_lease', renew_lease)
    missing = await gateway.call('edit', 'motion_edit', {})
    assert missing.error and missing.release_id and not renewed
    arguments = {'action': 'save_files', 'html': '<div data-clip-id="hero" data-track="text">Hello</div>'}
    for invalid_args in ({'operationId': 'invalid'}, {'width': 321}, {'patches': 'invalid'}):
        invalid = await gateway.call('edit', 'motion_edit', {**arguments, **invalid_args})
        assert invalid.error and invalid.release_id
        assert 'edit' not in gateway.calls
        assert not projects.snapshot(run.project_id).editorDocuments
    for content in ('not-json', '{}'):
        (tmp_path / 'patches.json').write_text(content)
        invalid = await gateway.call('edit', 'motion_edit', {**arguments, 'patchesPath': 'patches.json'})
        assert invalid.error and invalid.release_id
        assert not projects.snapshot(run.project_id).editorDocuments
    created = await gateway.call('edit', 'motion_edit', arguments)
    assert created.error is None and created.value['status'] == 'applied'
    assert not created.release_id
    editor_id = created.value['editorId']
    assert run.edited_documents == {editor_id: 1}
    assert (await gateway.call('edit', 'motion_edit', arguments)).value == created.value
    conflict = await gateway.call('edit', 'motion_edit', {**arguments, 'duration': 10})
    assert conflict.value['code'] == 'command_conflict'
    assert [str(doc.id) for doc in projects.snapshot(run.project_id).editorDocuments] == [editor_id]

    renewals_before_reads = len(renewed)
    for invalid_args in ({'editorId': 'invalid'}, {'revision': 'invalid'}, {'revision': 0},
                         {'scriptOffset': 'invalid'}, {'scriptLimit': 'invalid'}):
        invalid = await gateway.call('scene', 'motion_scene', {'editorId': editor_id, **invalid_args})
        assert invalid.error and invalid.release_id
        assert 'scene' not in gateway.calls
    scene = await gateway.call('scene', 'motion_scene', {'editorId': editor_id})
    assert scene.error is None and scene.value['editorId'] == editor_id
    assert scene.value['revision'] == 1
    conflict = await gateway.call('scene', 'motion_scene', {'editorId': editor_id, 'includeSource': True})
    assert conflict.value['code'] == 'command_conflict'
    assert len(renewed) == renewals_before_reads
    await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('validation_error', [False, True])
async def test_motion_failure_after_write_keeps_call_id_bound(gateway, monkeypatch, validation_error):
    from pydantic import TypeAdapter
    from opendirector.domain.creation.commands import parse_command

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Motion bound failure'})))
    projects.open(run.project_id, run.session)
    execute = projects.execute
    attempts = []

    def fail_after_write(*args, **kwargs):
        attempts.append(args[0].commandId)
        execute(*args, **kwargs)
        if validation_error:
            TypeAdapter(int).validate_python('invalid receipt', strict=True)
        raise ValueError('Failure after motion write')

    monkeypatch.setattr(projects, 'execute', fail_after_write)
    arguments = {'action': 'save_files', 'html': '<div data-clip-id="hero" data-track="text">Hello</div>'}
    failed = await gateway.call('edit', 'motion_edit', arguments)
    assert failed.error and not failed.release_id
    assert len(projects.snapshot(run.project_id).editorDocuments) == 1
    assert (await gateway.call('edit', 'motion_edit', arguments)).value == failed.value
    conflict = await gateway.call('edit', 'motion_edit', {**arguments, 'duration': 10})
    assert conflict.value['code'] == 'command_conflict'
    assert len(attempts) == 1
    await gateway.close()

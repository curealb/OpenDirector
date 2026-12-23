import asyncio
import os
import threading
from uuid import uuid4

import pytest
from pydantic import ValidationError

from capabilities import requires_posix

from opendirector.agent.context import RunContext
from opendirector.agent.gateway import ToolGateway, ToolResult, _AsyncRWLock
from opendirector.agent.canvas_links import canvas_link_guide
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
    check_tool_events_preserve_concrete_capability_error_codes()
    check_tool_event_preserves_nested_import_receipt_issue()


def check_tool_events_preserve_concrete_capability_error_codes():
    text = '最多支持 4 张图片，当前为 5 张。'
    result = ToolResult(value={'error': text, 'code': 'image_input_count'}, error=text)
    assert result.event('image.edit')['code'] == 'image_input_count'
    receipt = ToolResult(value={'status': 'rejected', 'issues': [
        {'code': 'capability_unavailable', 'message': '该模型不支持文字回复。'}]}, error='该模型不支持文字回复。')
    assert receipt.event('generation.submit')['code'] == 'capability_unavailable'
    assert receipt.event('generation.submit')['error'] == '该模型不支持文字回复。'


def check_tool_event_preserves_nested_import_receipt_issue():
    result = ToolResult(value={'status': 'rejected', 'receipt': {'issues': [
        {'code': 'timeline_font_coverage', 'message': 'Missing glyphs'}]}}, error='Missing glyphs')
    assert result.event('timeline.import_package')['code'] == 'timeline_font_coverage'
    result.value['receipt']['issues'].append({'code': 'timeline_asset_missing', 'message': 'Missing asset'})
    assert 'code' not in result.event('timeline.import_package')


def cross_turn_gateway_workspace(tmp_path, name):
    projects = CreationProjects(LocalProjects(tmp_path))
    project_id = uuid4()
    session = str(uuid4())
    projects.execute(parse_command(dict(type='project.create', projectId=project_id,
        commandId=uuid4(), payload={'name': name})), source='ui')
    projects.open(project_id, session)
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    def make_gateway(turn_id):
        run = RunContext(runtime='codex', project_id=project_id, turn_id=turn_id, session=session,
            directory=tmp_path, config=None, messages=[], selected_skills=[])
        return ToolGateway(business, run)
    return projects, project_id, session, make_gateway


def make_gateway_case(tmp_path):
    projects = CreationProjects(LocalProjects(tmp_path))
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    run = RunContext(runtime='codex', project_id=uuid4(), turn_id=uuid4(), session=str(uuid4()),
        directory=tmp_path, config=None, messages=[], selected_skills=[])
    return ToolGateway(business, run)


@pytest.fixture
def gateway(tmp_path):
    return make_gateway_case(tmp_path)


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
async def test_non_uuid_native_write_conflict_guides_receipt_lookup_by_original_command_id(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    await check_non_uuid_native_write_conflict_guides_receipt_lookup_by_original_command_id(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    await check_cli_call_id_conflict_guides_receipt_lookup_without_duplicate_writes(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    await check_non_cli_and_malformed_cli_call_ids_keep_turn_scoped_command_ids(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    await check_receipt_get_keeps_legacy_turn_scoped_cli_candidate(tmp_path)


async def check_non_uuid_native_write_conflict_guides_receipt_lookup_by_original_command_id(tmp_path):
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


async def check_cli_call_id_conflict_guides_receipt_lookup_without_duplicate_writes(tmp_path):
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
async def test_cli_operation_id_replays_assets_and_canvas_items_across_turns(tmp_path):
    projects, project_id, _, make_gateway = cross_turn_gateway_workspace(tmp_path, 'Cross-turn replay')
    first_turn, second_turn, third_turn = make_gateway(uuid4()), make_gateway(uuid4()), make_gateway(uuid4())
    operation_id = uuid4()
    call_id = f'cli:{operation_id}'
    arguments = {'type': 'asset.writeText', 'payload': {'name': 'stable.md', 'text': 'same input'}}

    applied = await first_turn.call(call_id, 'execute_command', arguments)
    assert applied.error is None and applied.value['status'] == 'applied'
    assert applied.value['commandId'] == str(operation_id)

    replay = await second_turn.call(call_id, 'execute_command', arguments)
    assert replay.error is None and replay.value == applied.value

    by_operation = await second_turn.call('lookup-operation', 'query',
        {'type': 'receipt.get', 'objectId': str(operation_id)})
    assert by_operation.error is None and by_operation.value == applied.value

    changed = {'type': 'asset.writeText', 'payload': {'name': 'changed.md', 'text': 'different input'}}
    conflict = await third_turn.call(call_id, 'execute_command', changed)
    assert conflict.error and conflict.value['code'] == 'command_conflict'
    assert conflict.value['receiptCommand'] == f'opendirector receipt show {operation_id}'
    assert f'opendirector receipt show {operation_id}' in conflict.value['guidance']
    snapshot = projects.snapshot(project_id)
    assert len(snapshot.assets) == 1
    asset = snapshot.assets[0]

    item_id = uuid4()
    shown_call = f'cli:{uuid4()}'
    show_arguments = {'type': 'canvas.show', 'payload': {'item': {
        'id': str(item_id), 'projectId': str(project_id), 'kind': 'text', 'title': 'Stable note',
        'binding': {'role': 'material', 'objectRef': {
            'assetId': str(asset.id), 'revision': asset.revision, 'fingerprint': asset.fingerprint, 'kind': 'text'}},
    }}}
    shown = await first_turn.call(shown_call, 'execute_command', show_arguments)
    assert shown.error is None and shown.value['status'] == 'applied'
    shown_replay = await second_turn.call(shown_call, 'execute_command', show_arguments)
    assert shown_replay.error is None and shown_replay.value == shown.value
    assert [item.id for item in projects.snapshot(project_id).canvasItems] == [item_id]
    await first_turn.close()
    await second_turn.close()
    await third_turn.close()


async def check_non_cli_and_malformed_cli_call_ids_keep_turn_scoped_command_ids(tmp_path):
    from opendirector.domain.creation.base import agent_command_id

    projects, project_id, _, make_gateway = cross_turn_gateway_workspace(tmp_path, 'Turn-scoped calls')
    turn, other_turn = uuid4(), uuid4()
    first, second = make_gateway(turn), make_gateway(other_turn)

    native = await first.call('native-call-1', 'execute_command',
        {'type': 'asset.writeText', 'payload': {'name': 'native.md', 'text': 'one'}})
    assert native.error is None
    assert native.value['commandId'] == str(agent_command_id(turn, 'native-call-1'))

    malformed_call = f'cli:not-a-uuid-{uuid4()}'
    malformed = await first.call(malformed_call, 'execute_command',
        {'type': 'asset.writeText', 'payload': {'name': 'malformed.md', 'text': 'two'}})
    assert malformed.error is None
    assert malformed.value['commandId'] == str(agent_command_id(turn, malformed_call))

    other_native = await second.call('native-call-1', 'execute_command',
        {'type': 'asset.writeText', 'payload': {'name': 'native-other.md', 'text': 'one'}})
    assert other_native.error is None
    assert other_native.value['commandId'] == str(agent_command_id(other_turn, 'native-call-1'))
    assert other_native.value['commandId'] != native.value['commandId']
    assert len(projects.snapshot(project_id).assets) == 3
    await first.close()
    await second.close()


async def check_receipt_get_keeps_legacy_turn_scoped_cli_candidate(tmp_path):
    from opendirector.domain.creation.base import agent_command_id

    projects, project_id, session, make_gateway = cross_turn_gateway_workspace(tmp_path, 'Legacy CLI receipt')
    turn, operation_id = uuid4(), uuid4()
    legacy_command_id = agent_command_id(turn, f'cli:{operation_id}')
    legacy = projects.execute(parse_command({
        'type': 'asset.writeText', 'commandId': legacy_command_id, 'projectId': project_id,
        'payload': {'name': 'legacy.md', 'text': 'old receipt'},
    }), session=session, source='agent')
    gateway = make_gateway(turn)
    looked_up = await gateway.call('lookup-legacy', 'query',
        {'type': 'receipt.get', 'objectId': str(operation_id)})
    assert looked_up.error is None
    assert looked_up.value['commandId'] == str(legacy_command_id)
    assert looked_up.value == legacy.model_dump(mode='json')
    await gateway.close()


@pytest.mark.anyio
async def test_failed_calls_replay_without_limiting_subsequent_calls(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_failed_calls_replay_without_limiting_subsequent_calls(gateway, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_timeline_errors_keep_the_code_at_the_agent_boundary(gateway, monkeypatch)


async def check_failed_calls_replay_without_limiting_subsequent_calls(gateway, monkeypatch):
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


async def check_timeline_errors_keep_the_code_at_the_agent_boundary(gateway, monkeypatch):
    async def reject(*args):
        raise ProjectError('Specific diagnostic', code='timeline_font_coverage')
    monkeypatch.setattr(gateway.business, 'execute', reject)
    result = await gateway.call('font-check', 'read_project', {})
    assert result.value == {'error': 'Specific diagnostic', 'code': 'timeline_font_coverage'}
    await gateway.close()


@pytest.mark.anyio
async def test_disconnect_keeps_committed_write_and_close_blocks_new_calls(gateway, monkeypatch):
    from opendirector.domain.creation.commands import parse_command

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Disconnected write'})))
    projects.open(run.project_id, run.session)

    committed, release = asyncio.Event(), asyncio.Event()
    execute = gateway.business.execute

    async def hold_write_response(*args, **kwargs):
        result = await execute(*args, **kwargs)
        if args[4] == 'execute_command':
            committed.set()
            await release.wait()
        return result

    monkeypatch.setattr(gateway.business, 'execute', hold_write_response)
    operation_id = str(uuid4())
    call_id = f'cli:{operation_id}'
    arguments = {'type': 'asset.writeText', 'payload': {'name': 'draft.md', 'text': 'saved'}}
    waiter = asyncio.create_task(gateway.call(call_id, 'execute_command', arguments))
    try:
        await asyncio.wait_for(committed.wait(), timeout=5)
        _, task = gateway.calls[call_id]
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        changed = {**arguments, 'payload': {**arguments['payload'], 'text': 'changed'}}
        conflict = await asyncio.wait_for(gateway.call(call_id, 'execute_command', changed), timeout=5)
        assert conflict.value['code'] == 'command_conflict'
        receipt = await asyncio.wait_for(
            gateway.call('lookup', 'query', {'type': 'receipt.get', 'objectId': operation_id}), timeout=5,
        )
        assert receipt.error is None and receipt.value['status'] == 'applied'

        close = asyncio.create_task(gateway.close())
        await asyncio.sleep(0)
        assert (await gateway.call('another', 'read_project', {})).error == '本轮工具入口已关闭。'
        assert not close.done()
    finally:
        release.set()
    await asyncio.wait_for(close, timeout=5)
    assert gateway.calls[call_id][1] is task
    assert task.result().value == receipt.value
    assert len(projects.snapshot(run.project_id).assets) == 1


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
async def test_skill_read_retries_rejected_file_with_original_id(tmp_path_factory):
    for kind in ['missing', 'directory', 'too-large']:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        gateway.roots = [tmp_path]
        invalid = tmp_path / kind
        if kind == 'directory':
            invalid.mkdir()
        elif kind == 'too-large':
            invalid.write_bytes(b'a' * 65537)
        valid = tmp_path / 'SKILL.md'
        valid.write_text('skill content', encoding='utf-8')

        rejected = await gateway.call('read', 'read', {'path': str(invalid)})
        assert rejected.value['code'] == 'invalid_input'
        corrected = {'path': str(valid)}
        accepted = await gateway.call('read', 'read', corrected)
        assert accepted.value == 'skill content'
        valid.write_text('new skill content', encoding='utf-8')
        assert (await gateway.call('read', 'read', corrected)).value == accepted.value
        assert (await gateway.call('read', 'read', {'path': str(invalid)})).value['code'] == 'command_conflict'
        await gateway.close()


@pytest.mark.anyio
async def test_skill_read_keeps_access_and_read_failures_bound(tmp_path_factory):
    for kind in ['outside', 'invalid-utf8', 'asset']:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        with pytest.MonkeyPatch.context() as monkeypatch:
            await check_skill_read_keeps_access_and_read_failures_bound(gateway, tmp_path, monkeypatch, kind)


async def check_skill_read_keeps_access_and_read_failures_bound(gateway, tmp_path, monkeypatch, kind):
    from unittest.mock import Mock

    skill = tmp_path / 'skill'
    skill.mkdir()
    gateway.roots = [skill]
    valid = skill / 'SKILL.md'
    valid.write_text('skill content', encoding='utf-8')
    if kind == 'asset':
        path = f'asset:{uuid4()}'
        open_media = Mock(side_effect=ProjectError('asset read failed'))
        monkeypatch.setattr(gateway.business.assets, 'open_media', open_media)
    else:
        target = tmp_path / 'outside.md' if kind == 'outside' else skill / 'invalid.md'
        target.write_bytes(b'\xff')
        path = str(target)

    failed = await gateway.call('read', 'read', {'path': path})
    assert failed.error and not failed.release_id
    if kind == 'outside':
        assert failed.value['code'] == 'operation_rejected'
    elif kind == 'invalid-utf8':
        target.write_text('now readable', encoding='utf-8')
    assert (await gateway.call('read', 'read', {'path': path})).value == failed.value
    assert (await gateway.call('read', 'read', {'path': str(valid)})).value['code'] == 'command_conflict'
    if kind == 'asset':
        open_media.assert_called_once()
    await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('tool', ['read', 'motion_inspect'])
async def test_file_stat_failure_keeps_original_receipt(gateway, saved_motion, tmp_path, monkeypatch, tool):
    import errno
    from pathlib import Path
    from unittest.mock import Mock
    from opendirector.application.motion import motion_web_render

    inspect = Mock(return_value={'ok': True})
    monkeypatch.setattr(motion_web_render, 'inspect_web_motion_frames', inspect)
    if tool == 'read':
        gateway.roots = [tmp_path]
        target = tmp_path / 'SKILL.md'
        target.write_text('skill content', encoding='utf-8')
        args = {'path': str(target)}
        changed_args = {'path': str(tmp_path / 'other.md')}
    else:
        target = tmp_path / 'sheets'
        target.mkdir()
        args = {'editorId': saved_motion['editorId'], 'outputDir': target.name}
        changed_args = {**args, 'outputDir': 'other'}
    stat_path = Path.stat

    def fail_target_stat(path, *args, **kwargs):
        if path == target and kwargs.get('follow_symlinks', True):
            raise OSError(errno.EBADF, 'cannot inspect file')
        return stat_path(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'stat', fail_target_stat)
        failed = await gateway.call('original', tool, args)

    assert failed.error and not failed.release_id
    assert (await gateway.call('original', tool, args)).value == failed.value
    changed = await gateway.call('original', tool, changed_args)
    assert changed.value['code'] == 'command_conflict'
    inspect.assert_not_called()
    fresh = await gateway.call('fresh', tool, args)
    assert fresh.value == ('skill content' if tool == 'read' else {'ok': True})
    await gateway.close()


@pytest.mark.anyio
async def test_voice_input_failure_releases_call_id_before_registry_call(tmp_path_factory):
    for name, arguments, invalid in [
        ('voice_list', {}, {'modelConfigId': 'invalid'}),
        ('voice_delete', {'voiceId': 'voice', 'connectionId': 'scope'}, {'modelConfigId': []}),
        ('voice_create', {'name': 'Voice', 'path': 'voice.wav', 'connectionId': 'scope'}, {'modelConfigId': None}),
        ('voice_create', {'name': 'Voice', 'path': 'voice.wav', 'connectionId': 'scope'}, {'path': []}),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        await check_voice_input_failure_releases_call_id_before_registry_call(gateway, tmp_path, name, arguments, invalid)


async def check_voice_input_failure_releases_call_id_before_registry_call(gateway, tmp_path, name, arguments, invalid):
    from unittest.mock import Mock

    registry = Mock()
    registry._config.return_value = (None, {'maxBytes': 100})
    registry.list.return_value = {'voices': []}
    registry.create.return_value = {'id': 'voice'}
    gateway.business.voices = registry
    gateway.execution_directory = tmp_path
    (tmp_path / 'voice.wav').write_bytes(b'recording')
    valid = {**arguments, 'modelConfigId': str(uuid4())}

    rejected = await gateway.call('voice', name, {**valid, **invalid})
    assert rejected.error and rejected.release_id
    assert not registry.mock_calls
    accepted = await gateway.call('voice', name, valid)
    assert accepted.error is None, accepted.value
    assert (await gateway.call('voice', name, valid)).value == accepted.value
    conflict = await gateway.call('voice', name, {**valid, 'modelConfigId': str(uuid4())})
    assert conflict.value['code'] == 'command_conflict'
    method = getattr(registry, name.removeprefix('voice_'))
    method.assert_called_once()
    assert method.call_args.args[0] == valid['modelConfigId']
    await gateway.close()


def make_voice_registry_case(gateway, tmp_path):
    from unittest.mock import Mock

    voices = Mock()
    voices._config.return_value = (None, {'maxBytes': 100})
    voices.create.return_value = {'id': 'created'}
    gateway.business.voices = voices
    gateway.execution_directory = tmp_path
    return voices


@pytest.fixture
def voice_registry(gateway, tmp_path):
    return make_voice_registry_case(gateway, tmp_path)


@pytest.mark.anyio
async def test_voice_create_retries_invalid_recording_with_original_id(tmp_path_factory):
    for corrected_path in ['ready.wav', 'input.wav']:
        for original_kind in ['missing', 'empty', 'directory']:
            tmp_path = tmp_path_factory.mktemp('case')
            gateway = make_gateway_case(tmp_path)
            voice_registry = make_voice_registry_case(gateway, tmp_path)
            await check_voice_create_retries_invalid_recording_with_original_id(gateway, tmp_path, voice_registry, corrected_path, original_kind)


async def check_voice_create_retries_invalid_recording_with_original_id(gateway, tmp_path, voice_registry, corrected_path, original_kind):
    original = tmp_path / 'input.wav'
    if original_kind == 'empty':
        original.touch()
    elif original_kind == 'directory':
        original.mkdir()
    arguments = {'modelConfigId': str(uuid4()), 'connectionId': 'scope', 'name': 'Voice', 'path': original.name}

    rejected = await gateway.call('register', 'voice_create', arguments)
    assert rejected.error
    if original_kind != 'missing':
        assert rejected.value['code'] == 'invalid_input'
    voice_registry.create.assert_not_called()
    if corrected_path == original.name and original.is_dir():
        original.rmdir()
    (tmp_path / corrected_path).write_bytes(b'recording')
    corrected = {**arguments, 'path': corrected_path}
    accepted = await gateway.call('register', 'voice_create', corrected)
    assert accepted.error is None, accepted.value
    assert accepted.value == {'id': 'created'}
    assert (await gateway.call('register', 'voice_create', corrected)).value == accepted.value
    conflict = await gateway.call('register', 'voice_create', {**corrected, 'name': 'Other'})
    assert conflict.value['code'] == 'command_conflict'
    voice_registry.create.assert_called_once()
    assert voice_registry.create.call_args.args == (arguments['modelConfigId'], b'recording')
    await gateway.close()


@pytest.mark.anyio
async def test_voice_create_keeps_outside_path_rejection_bound(gateway, tmp_path, voice_registry):
    args = {'modelConfigId': str(uuid4()), 'connectionId': 'scope', 'name': 'Voice', 'path': '../outside.wav'}
    rejected = await gateway.call('register', 'voice_create', args)
    assert rejected.value['code'] == 'operation_rejected' and not rejected.release_id
    (tmp_path / 'voice.wav').write_bytes(b'recording')
    conflict = await gateway.call('register', 'voice_create', {**args, 'path': 'voice.wav'})
    assert conflict.value['code'] == 'command_conflict'
    voice_registry.create.assert_not_called()
    await gateway.close()


@pytest.mark.anyio
async def test_voice_create_keeps_missing_host_directory_failure_bound(tmp_path_factory):
    for missing_part in ['root', 'ancestor']:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        voice_registry = make_voice_registry_case(gateway, tmp_path)
        work = tmp_path / 'host' / 'work'
        work.mkdir(parents=True)
        (work / 'voice.wav').write_bytes(b'recording')
        gateway.execution_directory = work
        missing = work if missing_part == 'root' else work.parent
        backup = tmp_path / 'backup'
        missing.rename(backup)
        args = {'modelConfigId': str(uuid4()), 'connectionId': 'scope', 'name': 'Voice', 'path': 'voice.wav'}
        failed = await gateway.call('register', 'voice_create', args)
        assert failed.error and not failed.release_id
        backup.rename(missing)
        assert (await gateway.call('register', 'voice_create', args)).value == failed.value
        corrected = {**args, 'name': 'Other'}
        assert (await gateway.call('register', 'voice_create', corrected)).value['code'] == 'command_conflict'
        voice_registry.create.assert_not_called()
        assert (await gateway.call('fresh', 'voice_create', corrected)).value == {'id': 'created'}
        await gateway.close()


def make_voice_project_case(gateway):
    run = gateway.run
    projects = gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Voice tools'})))
    projects.open(run.project_id, run.session)


@pytest.fixture
def voice_project(gateway):
    return make_voice_project_case(gateway)


@pytest.mark.anyio
async def test_voice_library_argument_retry_precedes_provider(tmp_path_factory):
    for tool, invalid, corrected, code in [
        ('voice_list', {'pageSize': 0}, {'pageSize': 1}, 'invalid_input'),  # 'page-size'
        ('voice_list', {'pageSize': 1, 'after': ' page2'}, {'pageSize': 1, 'after': 'page2'}, 'invalid_input'),  # 'malformed-cursor'
        ('voice_list', {'after': 'page2'}, {'pageSize': 1, 'after': 'page2'}, 'invalid_input'),  # 'cursor-needs-page-size'
        ('voice_create', {'name': '', 'refText': 'hello'}, {'refText': 'hello'}, 'voice_name_invalid'),  # 'voice-name'
        ('voice_create', {'refText': []}, {'refText': 'hello'}, 'invalid_input'),  # 'transcript-type'
        ('voice_create', {'refText': 'x' * 100_001}, {'refText': 'hello'}, 'voice_transcript_too_long'),  # 'transcript-length'
        ('voice_create', {}, {'refText': 'hello'}, 'voice_transcript_required'),  # 'missing-transcript'
        ('voice_create', {'refText': '  '}, {'refText': 'hello'}, 'voice_transcript_required'),  # 'blank-transcript'
        ('voice_create', {'refText': 'hello', 'speakerDescription': False}, {'refText': 'hello', 'speakerDescription': 'voice note'}, 'invalid_input'),  # 'description-type'
        ('voice_create', {'refText': 'hello', 'speakerDescription': 'x' * 4_001}, {'refText': 'hello', 'speakerDescription': 'voice note'}, 'voice_description_too_long'),  # 'description-length'
        ('voice_create', {'path': 'voice.txt'}, {'refText': 'hello'}, 'voice_format'),  # 'suffix'
        ('voice_create', {'path': 'renamed.mp3'}, {'refText': 'hello'}, 'voice_format'),  # 'container'
        ('voice_create', {'path': 'too-long.wav'}, {'refText': 'hello'}, 'voice_duration'),  # 'duration'
        ('voice_create', {'path': 'oversized.wav'}, {'refText': 'hello'}, 'voice_size'),  # 'byte-limit'
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        voice_project = make_voice_project_case(gateway)
        await check_voice_library_argument_retry_precedes_provider(gateway, voice_project, tmp_path, tool, invalid, corrected, code)


async def check_voice_library_argument_retry_precedes_provider(gateway, voice_project, tmp_path, tool, invalid, corrected, code):
    import httpx
    from test_voice_library import config, library, wav

    requests = []
    cursor_request = 'after' in invalid

    def respond(request):
        requests.append(request)
        if cursor_request:
            response = {'data': [{'id': 'alice', 'name': 'Alice'}], 'has_more': False}
        elif request.method == 'GET':
            response = {'voices': ['alice']}
        else:
            response = {'success': True, 'voice': {'name': 'Alice', 'embedding_source': 'audio', 'ref_text': 'hello'}}
        return httpx.Response(200, json=response)

    voice_config = config('MOSS-TTS-Drama3')
    if cursor_request:
        voice_config.update(modelId='moss-tts-1.5-flash', url='https://api.mosi.cn/v1', connectionType='api')
    gateway.business.voices = library(voice_config, respond)
    _, capabilities = gateway.business.voices._config(voice_config['id'])
    args = {'modelConfigId': voice_config['id']}
    if tool == 'voice_create' or cursor_request:
        args['connectionId'] = capabilities['connectionId']
    if tool == 'voice_create':
        gateway.execution_directory = tmp_path
        recording = wav()
        (tmp_path / 'voice.wav').write_bytes(recording)
        invalid_path = invalid.get('path')
        if invalid_path in {'voice.txt', 'renamed.mp3'}:
            (tmp_path / invalid_path).write_bytes(recording)
        elif invalid_path == 'too-long.wav':
            (tmp_path / invalid_path).write_bytes(wav(seconds=31))
        elif invalid_path == 'oversized.wav':
            with (tmp_path / invalid_path).open('wb') as stream:
                stream.truncate(capabilities['maxBytes'] + 1)
        args.update(name='Alice', consent='test', path='voice.wav')
        if invalid_path:
            invalid = {'refText': 'hello', **invalid}
    invalid = {**args, **invalid}
    corrected = {**args, **corrected}
    rejected = await gateway.call('voices', tool, invalid)
    assert rejected.value['code'] == code
    assert requests == []
    accepted = await gateway.call('voices', tool, corrected)
    assert accepted.error is None, accepted.value
    assert rejected.release_id
    assert (await gateway.call('voices', tool, corrected)).value == accepted.value
    assert (await gateway.call('voices', tool, invalid)).value['code'] == 'command_conflict'
    assert [request.method for request in requests] == ['POST' if tool == 'voice_create' else 'GET']
    if cursor_request:
        assert requests[0].url.params['after'] == 'page2'
        assert requests[0].url.params['limit'] == '1'
    await gateway.close()


@pytest.mark.anyio
async def test_voice_library_scope_and_provider_errors_keep_call_id_bound(tmp_path_factory):
    for failure, code, request_count in [
        ('missing-connection', 'voice_connection_changed', 0),
        ('stale-connection', 'voice_connection_changed', 0),
        ('unsupported-cursor', 'invalid_input', 0),
        ('provider-rejection', 'voice_provider_error', 1),
        ('missing-consent', 'voice_consent_required', 0),
        ('unreadable-audio', 'voice_audio_invalid', 0),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        await check_voice_library_scope_and_provider_errors_keep_call_id_bound(gateway, tmp_path, failure, code, request_count)


async def check_voice_library_scope_and_provider_errors_keep_call_id_bound(gateway, tmp_path, failure, code, request_count):
    import httpx
    from test_voice_library import config, library, wav

    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(400, json={'error': {'message': 'cursor rejected by provider'}})

    voice_config = config('MOSS-TTS-Drama3')
    if failure not in {'unsupported-cursor', 'missing-consent', 'unreadable-audio'}:
        voice_config.update(modelId='moss-tts-1.5-flash', url='https://api.mosi.cn/v1', connectionType='api')
    gateway.business.voices = library(voice_config, respond)
    _, capabilities = gateway.business.voices._config(voice_config['id'])
    args = {'modelConfigId': voice_config['id'], 'connectionId': capabilities['connectionId']}
    if failure in {'missing-consent', 'unreadable-audio'}:
        gateway.execution_directory = tmp_path
        (tmp_path / 'voice.wav').write_bytes(wav())
        tool = 'voice_create'
        changed = {**args, 'name': 'Alice', 'path': 'voice.wav', 'consent': 'test', 'refText': 'hello'}
        if failure == 'unreadable-audio':
            (tmp_path / 'broken.wav').write_bytes(b'not a WAV file')
            args = {**changed, 'path': 'broken.wav'}
        else:
            args.update(name='Alice', path='voice.wav', refText=[])
    else:
        tool = 'voice_list'
        args.update(pageSize=1, after=' page2' if failure != 'provider-rejection' else 'page2')
        if failure == 'missing-connection':
            del args['connectionId']
        if failure == 'stale-connection':
            args['connectionId'] = 'stale'
        changed = {**args, 'connectionId': capabilities['connectionId'], 'after': 'page3'}

    rejected = await gateway.call('voices', tool, args)
    assert rejected.value['code'] == code and not rejected.release_id
    assert (await gateway.call('voices', tool, args)).value == rejected.value
    assert (await gateway.call('voices', tool, changed)).value['code'] == 'command_conflict'
    assert len(requests) == request_count
    await gateway.close()


@pytest.mark.anyio
async def test_voice_create_service_file_error_keeps_call_id_bound(tmp_path_factory):
    for failure_type in [FileNotFoundError, ProjectError]:
        for failing_method in ['_config', 'create']:
            tmp_path = tmp_path_factory.mktemp('case')
            gateway = make_gateway_case(tmp_path)
            voice_registry = make_voice_registry_case(gateway, tmp_path)
            service_call = getattr(voice_registry, failing_method)
            service_call.side_effect = failure_type('service file unavailable')
            (tmp_path / 'voice.wav').write_bytes(b'recording')
            arguments = {'modelConfigId': str(uuid4()), 'connectionId': 'scope', 'name': 'Voice', 'path': 'voice.wav'}

            failed = await gateway.call('register', 'voice_create', arguments)
            assert failed.error == 'service file unavailable' and not failed.release_id
            assert (await gateway.call('register', 'voice_create', arguments)).value == failed.value
            conflict = await gateway.call('register', 'voice_create', {**arguments, 'name': 'Other'})
            assert conflict.value['code'] == 'command_conflict'
            service_call.assert_called_once()
            await gateway.close()


@pytest.mark.anyio
async def test_voice_provider_failure_keeps_call_id_bound(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    voice_project = make_voice_project_case(gateway)
    await check_voice_provider_failure_keeps_call_id_bound(gateway, voice_project)
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    voice_project = make_voice_project_case(gateway)
    await check_voice_delete_retries_invalid_identity_before_provider_lookup(gateway, voice_project)


async def check_voice_provider_failure_keeps_call_id_bound(gateway, voice_project):
    from unittest.mock import Mock

    def fail_after_submit(*args, before_submit):
        before_submit()
        raise ValueError('no provider confirmation')

    registry = Mock()
    registry.delete.side_effect = fail_after_submit
    gateway.business.voices = registry
    valid = {'modelConfigId': str(uuid4()), 'voiceId': 'voice', 'connectionId': 'scope'}
    failed = await gateway.call('voice', 'voice_delete', valid)
    assert failed.error and not failed.release_id
    assert (await gateway.call('voice', 'voice_delete', valid)).value == failed.value
    conflict = await gateway.call('voice', 'voice_delete', {**valid, 'voiceId': 'other'})
    assert conflict.value['code'] == 'command_conflict'
    registry.delete.assert_called_once()
    assert registry.delete.call_args.args == (valid['modelConfigId'], 'voice', 'scope')
    await gateway.close()


async def check_voice_delete_retries_invalid_identity_before_provider_lookup(gateway, voice_project):
    import httpx
    from test_voice_library import config, library

    requests = []

    def provider(request):
        requests.append((request.method, request.url.path))
        if request.method == 'GET':
            return httpx.Response(200, json={'voices': ['alice'], 'uploaded_voices': [{'name': 'Alice'}]})
        assert request.method == 'DELETE' and request.url.path.endswith('/alice')
        return httpx.Response(200, json={'success': True})

    voice_config = config('MOSS-TTS-Drama3')
    gateway.business.voices = library(voice_config, provider)
    _, capabilities = gateway.business.voices._config(voice_config['id'])
    correct = {'modelConfigId': voice_config['id'], 'connectionId': capabilities['connectionId'], 'voiceId': 'alice'}
    for invalid in ([], {}, ' ', 'folder/voice'):
        rejected = await gateway.call('delete', 'voice_delete', {**correct, 'voiceId': invalid})
        assert rejected.value['code'] == 'voice_not_found' and rejected.release_id
        assert not requests

    deleted = await gateway.call('delete', 'voice_delete', correct)
    assert deleted.error is None and deleted.value['deleted']
    assert (await gateway.call('delete', 'voice_delete', correct)).value == deleted.value
    unknown = {**correct, 'voiceId': 'removed'}
    assert (await gateway.call('delete', 'voice_delete', unknown)).value['code'] == 'command_conflict'
    assert [method for method, _ in requests] == ['GET', 'DELETE']

    failed = await gateway.call('missing', 'voice_delete', unknown)
    assert failed.value['code'] == 'voice_not_found' and not failed.release_id
    assert (await gateway.call('missing', 'voice_delete', unknown)).value == failed.value
    assert (await gateway.call('missing', 'voice_delete', correct)).value['code'] == 'command_conflict'
    assert [method for method, _ in requests] == ['GET', 'DELETE', 'GET']
    await gateway.close()


@pytest.mark.anyio
async def test_unreadable_harness_settings_keep_regular_models_visible_to_agent_tools(gateway):
    from opendirector.domain.creation.harness_sources import harness_config_id

    projects, run, configs = gateway.business.projects, gateway.run, gateway.business.configs
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Model catalog'})))
    standard = configs.save('agent', 'http://models.test/v1', 'ordinary-text', '', auth_mode='none')
    configs.harness_path.mkdir()

    project = await gateway.call('project', 'read_project', {})
    assert project.error is None, project.value
    assert [(model['id'], model['modelId']) for model in project.value['models']] == [
        (standard['id'], 'ordinary-text'),
    ]
    schema = await gateway.call('schema', 'command_schema', {
        'type': 'generationSpec.update', 'modelConfigId': standard['id'],
    })
    assert schema.error is None, schema.value
    with pytest.raises(ProjectError) as failure:
        configs.harness_catalog()
    assert failure.value.code == 'harness_settings'
    with pytest.raises(ProjectError) as missing:
        configs.resolve(str(uuid4()), 'agent')
    assert missing.value.status == 409 and missing.value.code == 'operation_rejected'
    with pytest.raises(ProjectError) as harness:
        configs.resolve(harness_config_id('codex', 'agent'), 'agent')
    assert harness.value.code == 'harness_settings'
    await gateway.close()


@pytest.mark.anyio
async def test_command_schema_validates_present_model_id_before_config_lookup(gateway, monkeypatch):
    from unittest.mock import Mock

    model_id = str(uuid4())
    configs = Mock(return_value=[{'id': model_id, 'kind': 'agent'}])
    monkeypatch.setattr(gateway.business.configs, 'list', configs)
    args = {'type': 'canvas.hide'}
    root = await gateway.call('unfiltered', 'command_schema', args)
    assert root.error is None and root.value['command'] == 'canvas.hide'
    assert (await gateway.call('empty', 'command_schema', {**args, 'path': ''})).value == root.value
    for bad_id in (None, '', [], 'malformed'):
        rejected = await gateway.call('schema', 'command_schema', {**args, 'modelConfigId': bad_id})
        assert rejected.error and rejected.release_id
    configs.assert_not_called()

    valid = {**args, 'modelConfigId': model_id}
    accepted = await gateway.call('schema', 'command_schema', valid)
    assert accepted.error is None, accepted.value
    assert (await gateway.call('schema', 'command_schema', valid)).value == accepted.value
    assert (await gateway.call('schema', 'command_schema', args)).value['code'] == 'command_conflict'
    configs.assert_called_once()

    unknown = await gateway.call('lookup', 'command_schema', {**args, 'modelConfigId': str(uuid4())})
    assert unknown.error and not unknown.release_id
    assert (await gateway.call('lookup', 'command_schema', valid)).value['code'] == 'command_conflict'
    await gateway.close()


@pytest.mark.anyio
async def test_command_schema_retries_wrong_path_type_before_config_lookup(tmp_path_factory):
    for path in [None, [], 0, False, {}, ['payload']]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        with pytest.MonkeyPatch.context() as monkeypatch:
            from unittest.mock import Mock

            model_id = str(uuid4())
            configs = Mock(return_value=[{'id': model_id, 'kind': 'agent'}])
            monkeypatch.setattr(gateway.business.configs, 'list', configs)
            args = {'type': 'canvas.hide', 'modelConfigId': model_id}
            rejected = await gateway.call('schema', 'command_schema', {**args, 'path': path})
            assert rejected.error and rejected.release_id
            configs.assert_not_called()
            corrected = {**args, 'path': 'payload'}
            accepted = await gateway.call('schema', 'command_schema', corrected)
            assert accepted.error is None and accepted.value['path'] == 'payload'
            assert (await gateway.call('schema', 'command_schema', corrected)).value == accepted.value
            assert (await gateway.call('schema', 'command_schema', args)).value['code'] == 'command_conflict'
            configs.assert_called_once()
            await gateway.close()


@pytest.mark.anyio
async def test_command_schema_retries_invalid_field_path(tmp_path_factory):
    for path in ['paylod', 'payload.']:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        args = {'type': 'canvas.hide'}
        rejected = await gateway.call('schema', 'command_schema', {**args, 'path': path})
        assert rejected.value['code'] == 'help_field_invalid' and rejected.release_id
        corrected = {**args, 'path': 'payload'}
        accepted = await gateway.call('schema', 'command_schema', corrected)
        assert accepted.error is None and accepted.value['path'] == 'payload'
        assert (await gateway.call('fresh', 'command_schema', corrected)).value == accepted.value
        assert (await gateway.call('schema', 'command_schema', corrected)).value == accepted.value
        assert (await gateway.call('schema', 'command_schema', args)).value['code'] == 'command_conflict'
        await gateway.close()


@pytest.mark.anyio
async def test_command_schema_config_failure_keeps_field_lookup_bound(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_command_schema_config_failure_keeps_field_lookup_bound(gateway, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    await check_canvas_hide_schema_and_field_errors(gateway)


async def check_command_schema_config_failure_keeps_field_lookup_bound(gateway, monkeypatch):
    from unittest.mock import Mock

    configs = Mock(side_effect=ProjectError('lookup failed', code='help_field_invalid'))
    monkeypatch.setattr(gateway.business.configs, 'list', configs)
    args = {'type': 'canvas.hide', 'path': 'payload', 'modelConfigId': str(uuid4())}
    failed = await gateway.call('schema', 'command_schema', args)
    assert failed.value['code'] == 'help_field_invalid' and not failed.release_id
    assert (await gateway.call('schema', 'command_schema', args)).value == failed.value
    assert (await gateway.call('schema', 'command_schema', {**args, 'path': ''})).value['code'] == 'command_conflict'
    configs.assert_called_once()
    await gateway.close()


async def check_canvas_hide_schema_and_field_errors(gateway):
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
async def test_clear_canvas_preserves_contents_and_respects_locks(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    await check_clear_canvas_preserves_contents_and_respects_locks(gateway)
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    await check_batch_schema_and_rejection_preserve_agent_scope(gateway)
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    await check_agent_batch_returns_persisted_canvas_placement(gateway)


async def check_clear_canvas_preserves_contents_and_respects_locks(gateway):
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


async def check_batch_schema_and_rejection_preserve_agent_scope(gateway):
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


async def check_agent_batch_returns_persisted_canvas_placement(gateway):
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
async def test_read_project_receipt_exposes_canvas_link_guide(gateway):
    projects, run = gateway.business.projects, gateway.run
    project_id = str(run.project_id)
    projects.execute(parse_command(dict(type='project.create', projectId=project_id,
        commandId=uuid4(), payload={'name': 'Canvas link receipt'})))
    projects.open(run.project_id, run.session)
    result = await gateway.call('guide', 'read_project', {})
    assert not result.error, result
    assert result.value['canvasLinks'] == canvas_link_guide()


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
async def test_missing_versions_identify_target(tmp_path_factory):
    for kind, payload, object_type in [
        ('generation.submit', {'specId': str(uuid4()), 'expectedSpecRevision': 1}, 'generation_spec'),
        ('canvas.hide', {'itemId': str(uuid4())}, 'canvas_item'),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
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
async def test_close_drains_malformed_pending_query_and_closes_motion_inspector(tmp_path_factory):
    for query_type in [[], {}]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        from unittest.mock import Mock

        inspector = Mock()
        gateway.motion_inspect_session = inspector
        async with gateway._rw_lock.write_lock():
            caller = asyncio.create_task(gateway.call('malformed', 'query', {'type': query_type}))
            await asyncio.sleep(0)
            assert not gateway.calls['malformed'][1].done()
            closing = asyncio.create_task(gateway.close())
            await asyncio.sleep(0)
        try:
            await asyncio.wait_for(closing, timeout=1)
            assert gateway.calls['malformed'][1].done()
            assert gateway.motion_inspect_session is None
            inspector.close.assert_called_once_with()
        finally:
            assert (await caller).error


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
async def test_active_turn_recovers_expired_agent_lease_unless_project_moved_or_trashed(tmp_path_factory):
    for project_change in ['rename', 'trash']:
        for lease_state in ['expired', 'swept']:
            tmp_path = tmp_path_factory.mktemp('case')
            await check_active_turn_recovers_expired_agent_lease_unless_project_moved_or_trashed(tmp_path, lease_state, project_change)


async def check_active_turn_recovers_expired_agent_lease_unless_project_moved_or_trashed(tmp_path, lease_state, project_change):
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
    if project_change == 'rename':
        assert projects.renew_agent_turn_lease(pid, agent_session, project_dir) is True
        after_rename = await gw.call('after-rename', 'execute_command', {
            'type': 'generationSpec.create',
            'payload': {'spec': {
                'id': str(uuid4()), 'projectId': str(pid), 'kind': 'image',
                'purpose': 'generation', 'modelConfigId': str(uuid4()),
            }},
        })
        assert after_rename.error is None, after_rename.value
        assert after_rename.value['status'] == 'applied'
        with store.transaction() as db:
            db.execute('DELETE FROM sessions WHERE id=?', (store.agent_session_key(agent_session),))
    else:
        assert projects.renew_agent_turn_lease(pid, agent_session, project_dir) is False
        refused = await gw.call('after-move', 'execute_command', {
            'type': 'generationSpec.create',
            'payload': {'spec': {
                'id': str(uuid4()), 'projectId': str(pid), 'kind': 'image',
                'purpose': 'generation', 'modelConfigId': str(uuid4()),
            }},
        })
        assert refused.error is not None
        assert refused.value.get('code') == 'not_found'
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
    for submit_tool in ('audio_transcribe', 'video_matting', 'video_depth_capture', 'video_mask_composite'):
        assert _requires_edit_lease(submit_tool, {}) is True
    for task_tool in ('transcription_task', 'compression_task', 'structure_reference_task', 'blockout_task',
                      'matting_task', 'depth_capture_task', 'mask_composite_task'):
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
async def test_invalid_tool_arguments_allow_corrected_input_with_same_call_id(tmp_path_factory):
    for arguments in [None, [], {}, {'path': 7}, {'path': 'unused', 'unknown': True}]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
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
async def test_malformed_asset_uri_allows_same_id_retry_before_open(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_malformed_asset_uri_allows_same_id_retry_before_open(gateway, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    await check_invalid_project_view_allows_corrected_input_with_same_call_id(gateway)
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_project_reference_shape_retry_precedes_snapshot_but_foreign_references_stay_bound(gateway, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_model_availability_refresh_retries_only_local_arguments(gateway, monkeypatch)


async def check_malformed_asset_uri_allows_same_id_retry_before_open(gateway, monkeypatch):
    from unittest.mock import Mock

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Read asset retry'})))
    projects.open(run.project_id, run.session)
    written = await gateway.call('write', 'execute_command', {
        'type': 'asset.writeText', 'payload': {'name': 'review.txt', 'text': 'saved text'},
    })
    assert written.value['status'] == 'applied'
    asset_id = projects.snapshot(run.project_id).assets[0].id
    open_media = Mock(wraps=gateway.business.assets.open_media)
    monkeypatch.setattr(gateway.business.assets, 'open_media', open_media)

    for path in ('asset:invalid', 'asset:'):
        rejected = await gateway.call('read', 'read', {'path': path})
        assert rejected.error and rejected.release_id
        open_media.assert_not_called()
    corrected = {'path': f'asset:{asset_id}'}
    result = await gateway.call('read', 'read', corrected)
    assert result.error is None and result.value == 'saved text'
    assert (await gateway.call('read', 'read', corrected)).value == result.value
    open_media.assert_called_once_with(run.project_id, asset_id)
    await gateway.close()


async def check_invalid_project_view_allows_corrected_input_with_same_call_id(gateway):
    from opendirector.domain.creation.commands import parse_command

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Project view retry'})))

    invalid = await gateway.call('view', 'read_project', {'view': ['summary']})
    assert invalid.error and invalid.release_id
    corrected = await gateway.call('view', 'read_project', {'view': 'summary'})
    assert corrected.error is None
    assert corrected.value['project']['view'] == 'summary'
    assert corrected.value['project']['project']['id'] == str(run.project_id)
    await gateway.close()


async def check_project_reference_shape_retry_precedes_snapshot_but_foreign_references_stay_bound(gateway, monkeypatch):
    from unittest.mock import Mock

    from opendirector.agent.references import TurnReference
    from opendirector.application.creation.creation_canvas import asset_ref

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Project reference retry'})))
    projects.open(run.project_id, run.session)
    written = await gateway.call('asset', 'execute_command', {
        'type': 'asset.writeText', 'payload': {'name': 'source.md', 'text': 'Source'}})
    assert written.error is None
    source = asset_ref(projects.snapshot(run.project_id).assets[-1])
    target = TurnReference(id=uuid4(), name='Earlier reference', asset=source)
    run.earlier_references = (target,)
    run.turn_references = (TurnReference(id=uuid4(), name='Current reference', asset=source),)
    snapshot = Mock(wraps=projects.snapshot)
    monkeypatch.setattr(projects, 'snapshot', snapshot)

    for invalid in ('not-a-list', [], ['not-a-uuid']):
        rejected = await gateway.call('references', 'read_project', {'referenceIds': invalid})
        assert rejected.error and rejected.release_id
    snapshot.assert_not_called()
    args = {'referenceIds': [str(target.id), str(target.id)]}
    accepted = await gateway.call('references', 'read_project', args)
    assert accepted.error is None
    assert accepted.value['turnReferences'] == [target.observation()]
    assert (await gateway.call('references', 'read_project', args)).value == accepted.value
    assert (await gateway.call('references', 'read_project', {})).value['code'] == 'command_conflict'

    foreign = {'referenceIds': [str(uuid4())]}
    denied = await gateway.call('foreign', 'read_project', foreign)
    assert denied.value['code'] == 'reference_invalid' and not denied.release_id
    assert (await gateway.call('foreign', 'read_project', foreign)).value == denied.value
    assert (await gateway.call('foreign', 'read_project', args)).value['code'] == 'command_conflict'
    await gateway.close()


async def check_model_availability_refresh_retries_only_local_arguments(gateway, monkeypatch):
    from unittest.mock import Mock

    availability = gateway.business.availability
    configs = gateway.business.configs
    model = configs.save('agent', 'http://models.test/v1', 'demo', '',
                         connection_type='self_hosted', auth_mode='none')
    catalog = Mock(wraps=configs.list)
    probe = Mock()
    monkeypatch.setattr(configs, 'list', catalog)
    monkeypatch.setattr(availability.probe, 'query_many', probe)
    for invalid in ({'configIds': []}, {'manual': True}):
        rejected = await gateway.call('refresh', 'model_availability', {'refresh': True, **invalid})
        assert rejected.value['code'] == 'invalid_input' and rejected.release_id
    catalog.assert_not_called()
    probe.assert_not_called()

    args = {'refresh': True, 'manual': True, 'configIds': [model['id']]}
    accepted = await gateway.call('refresh', 'model_availability', args)
    assert accepted.error is None, accepted.value
    assert accepted.value['models'][0]['configId'] == model['id']
    assert (await gateway.call('refresh', 'model_availability', args)).value == accepted.value
    probe.assert_called_once()

    probe.side_effect = ProjectError('probe failed', 422)
    denied = await gateway.call('failed-refresh', 'model_availability', args)
    assert denied.value['code'] == 'invalid_input' and not denied.release_id
    assert (await gateway.call('failed-refresh', 'model_availability', args)).value == denied.value
    assert (await gateway.call('failed-refresh', 'model_availability', {})).value['code'] == 'command_conflict'
    assert probe.call_count == 2
    listed = await gateway.call('list-models', 'model_availability', {'configIds': [], 'manual': True})
    assert listed.error is None and listed.value == accepted.value
    assert probe.call_count == 2
    await gateway.close()


@pytest.mark.anyio
async def test_invalid_prompt_item_id_allows_corrected_input_with_same_call_id(tmp_path_factory):
    for invalid_item_id in ['invalid-uuid', ['invalid-uuid']]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        with pytest.MonkeyPatch.context() as monkeypatch:
            await check_invalid_prompt_item_id_allows_corrected_input_with_same_call_id(gateway, monkeypatch, invalid_item_id)


async def check_invalid_prompt_item_id_allows_corrected_input_with_same_call_id(gateway, monkeypatch, invalid_item_id):
    item_id = uuid4()
    prompt = 'A street at dusk'
    calls = []

    async def rewrite(project_id, item_id, draft, *args):
        calls.append((project_id, item_id, draft))
        return {'prompt': 'A quiet street at dusk', 'skill': 'video', 'audioOmitted': False}

    monkeypatch.setattr(gateway.business.prompt_optimization, 'rewrite', rewrite)
    invalid = await gateway.call('rewrite', 'prompt_optimize', {'itemId': invalid_item_id, 'prompt': prompt})
    assert invalid.error and invalid.release_id
    assert not calls
    corrected = await gateway.call('rewrite', 'prompt_optimize', {'itemId': str(item_id), 'prompt': prompt})
    assert corrected.error is None and corrected.value['prompt'] == 'A quiet street at dusk'
    assert calls == [(gateway.run.project_id, item_id, prompt)]
    await gateway.close()


@pytest.mark.anyio
async def test_prompt_draft_retry_distinguishes_local_markers_from_project_references(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_prompt_draft_retry_distinguishes_local_markers_from_project_references(gateway, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_text_asset_retry_precedes_staging_and_keeps_staging_failures_bound(gateway, monkeypatch)


async def check_prompt_draft_retry_distinguishes_local_markers_from_project_references(gateway, monkeypatch):
    from unittest.mock import AsyncMock, Mock

    run, projects = gateway.run, gateway.business.projects
    item_id = str(uuid4())
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Prompt draft retry'})))
    projects.open(run.project_id, run.session)
    projects.execute(parse_command(dict(type='canvas.show', projectId=run.project_id, commandId=uuid4(),
        payload={'item': {'id': item_id, 'projectId': str(run.project_id), 'kind': 'image',
            'position': {'x': 0, 'y': 0}, 'binding': {'role': 'empty'}}})), session=run.session)
    snapshot = Mock(wraps=projects.snapshot)
    rewrite = AsyncMock(return_value='A quiet street at dusk')
    monkeypatch.setattr(projects, 'snapshot', snapshot)
    monkeypatch.setattr(gateway.business.prompt_optimization, 'cli_rewrite', rewrite)
    correct = {'itemId': item_id, 'prompt': 'A street at dusk'}
    for draft, code in [('  ', 'prompt_optimization_empty'),
                        ('A street [[OD_REF_1]]', 'prompt_optimization_refs')]:
        denied = await gateway.call('rewrite', 'prompt_optimize', {**correct, 'prompt': draft})
        assert denied.value['code'] == code and denied.release_id
    snapshot.assert_not_called()
    rewrite.assert_not_called()

    accepted = await gateway.call('rewrite', 'prompt_optimize', correct)
    assert accepted.error is None and accepted.value['prompt'] == 'A quiet street at dusk'
    assert (await gateway.call('rewrite', 'prompt_optimize', correct)).value == accepted.value
    foreign = {**correct, 'prompt': 'A street [[OD_REF_1]]', 'inlineReferences': [str(uuid4())]}
    denied = await gateway.call('foreign', 'prompt_optimize', foreign)
    assert denied.value['code'] == 'prompt_optimization_refs' and not denied.release_id
    assert (await gateway.call('foreign', 'prompt_optimize', foreign)).value == denied.value
    assert (await gateway.call('foreign', 'prompt_optimize', correct)).value['code'] == 'command_conflict'
    assert snapshot.call_count == 2
    rewrite.assert_awaited_once()
    await gateway.close()


async def check_text_asset_retry_precedes_staging_and_keeps_staging_failures_bound(gateway, monkeypatch):
    from unittest.mock import Mock

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Text asset retry'})))
    projects.open(run.project_id, run.session)
    uploads = gateway.business.assets.uploads
    begin = Mock(wraps=uploads.begin)
    monkeypatch.setattr(uploads, 'begin', begin)

    def request(name, text):
        return {'type': 'asset.writeText', 'payload': {'name': name, 'text': text}}

    for name, text in [('draft.csv', 'Subtitle'), ('sub/draft.md', 'Subtitle'), ('draft.md', '界' * 350_000)]:
        denied = await gateway.call('write', 'execute_command', request(name, text))
        assert denied.value['code'] == 'invalid_input' and denied.release_id
    begin.assert_not_called()
    assert not projects.snapshot(run.project_id).assets

    correct = request('draft.md', 'Subtitle')
    accepted = await gateway.call('write', 'execute_command', correct)
    assert accepted.error is None and accepted.value['status'] == 'applied'
    assert (await gateway.call('write', 'execute_command', correct)).value == accepted.value
    assert (await gateway.call('write', 'execute_command', request('other.md', 'Subtitle'))).value['code'] == 'command_conflict'
    begin.assert_called_once()
    assert len(projects.snapshot(run.project_id).assets) == 1

    begin.side_effect = ProjectError('staging failed', 413)
    denied = await gateway.call('staging-failure', 'execute_command', correct)
    assert denied.value['code'] == 'invalid_input' and not denied.release_id
    assert (await gateway.call('staging-failure', 'execute_command', correct)).value == denied.value
    assert (await gateway.call('staging-failure', 'execute_command', request('other.md', 'Subtitle'))).value['code'] == 'command_conflict'
    assert begin.call_count == 2
    assert len(projects.snapshot(run.project_id).assets) == 1
    await gateway.close()


@pytest.mark.anyio
async def test_cancelled_waiter_releases_call_id_after_validation_rejection(gateway, tmp_path):
    resource = tmp_path / 'resource.md'
    resource.write_text('tool input retry')
    gateway.roots = [tmp_path]

    async with gateway._rw_lock.write_lock():
        waiter = asyncio.create_task(gateway.call('read', 'read', {'path': 7}))
        await asyncio.sleep(0)
        _, task = gateway.calls['read']
        assert not task.done()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

    invalid = await asyncio.wait_for(task, timeout=5)
    assert invalid.error and invalid.release_id
    assert 'read' not in gateway.calls
    corrected = await gateway.call('read', 'read', {'path': str(resource)})
    assert corrected.error is None, corrected.value
    assert corrected.value == 'tool input retry'
    await gateway.close()


@pytest.mark.anyio
async def test_invalid_query_allows_corrected_input_with_same_call_id(tmp_path_factory):
    for arguments in [
        {'type': 'canvas_items'}, {'type': 'canvas.status'},
        {'type': 'project.get', 'unknown': True}, {'type': 'project.get', 'projectId': str(uuid4())},
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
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
async def test_post_dispatch_failure_recovers_receipt_and_keeps_call_id_bound(tmp_path_factory):
    for validation_error in [False, True]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        with pytest.MonkeyPatch.context() as monkeypatch:
            await check_post_dispatch_failure_recovers_receipt_and_keeps_call_id_bound(gateway, monkeypatch, validation_error)


async def check_post_dispatch_failure_recovers_receipt_and_keeps_call_id_bound(gateway, monkeypatch, validation_error):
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
async def test_task_tool_input_failure_releases_id_before_service_dispatch(tmp_path_factory):
    for name, parameters, tool in [
        ('audio_transcribe', {}, 'audio-transcribe'),
        ('transcription_task', {'action': 'get'}, 'audio-transcribe'),
        ('video_compress', {'preset': 'preview'}, 'video-compress'),
        ('video_matting', {}, 'video-matting'),
        ('video_depth_capture', {}, 'video-depth-capture'),
        ('video_mask_composite', {}, 'video-mask-composite'),
        ('matting_task', {'action': 'get'}, 'video-matting'),
        ('depth_capture_task', {'action': 'get'}, 'video-depth-capture'),
        ('mask_composite_task', {'action': 'get'}, 'video-mask-composite'),
        ('video_structure_reference', {'resolution': '480P', 'output': 'subject-depth'}, 'video-structure-reference'),
        ('video_blockout', {}, 'video-blockout'),
        ('compression_task', {'action': 'get'}, 'video-compress'),
        ('structure_reference_task', {'action': 'get'}, 'video-structure-reference'),
        ('blockout_task', {'action': 'get'}, 'video-blockout'),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        await check_task_tool_input_failure_releases_id_before_service_dispatch(gateway, name, parameters, tool)


async def check_task_tool_input_failure_releases_id_before_service_dispatch(gateway, name, parameters, tool):
    from types import SimpleNamespace

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Media task tool'})))
    projects.open(run.project_id, run.session)
    calls = []

    async def submit(project_id, request, session):
        calls.append(request)
        return {'id': request['id'], 'tool': request['tool'], 'status': 'queued'}

    def get(project_id, task_id):
        calls.append(task_id)
        return {'id': task_id, 'tool': tool, 'status': 'succeeded'}

    gateway.business.generation = SimpleNamespace(tool_tasks=SimpleNamespace(submit=submit, get=get))
    arguments = {'taskId': str(uuid4()), **parameters}
    invalid_arguments = [{'taskId': value} for value in ('invalid-uuid', [], {}, None)]
    if name == 'video_mask_composite':
        sources = [str(uuid4()), str(uuid4())]
        arguments['sourceAssetIds'] = sources
        invalid_arguments.extend({'sourceAssetIds': value} for value in (
            None, [], sources[:1], sources + sources[:1], [sources[0], 'invalid-uuid']))
    elif name == 'audio_transcribe' or name.startswith('video_'):
        arguments['sourceAssetId'] = str(uuid4())
        invalid_arguments.extend({'sourceAssetId': value} for value in ('invalid-uuid', None, []))
        if name == 'audio_transcribe':
            arguments['modelConfigId'] = str(uuid4())
            invalid_arguments.extend({'modelConfigId': value} for value in ('invalid-uuid', None, []))
    else:
        invalid_arguments.extend({'action': value} for value in ('canel', [], {}))
    for invalid_fields in invalid_arguments:
        invalid = await gateway.call('task', name, {**arguments, **invalid_fields})
        assert invalid.error and invalid.release_id
        assert 'task' not in gateway.calls and not calls
    accepted = await gateway.call('task', name, arguments)
    assert accepted.error is None and not accepted.release_id
    assert (await gateway.call('task', name, arguments)).value == accepted.value
    conflict = await gateway.call('task', name, {**arguments, 'taskId': str(uuid4())})
    assert conflict.value['code'] == 'command_conflict'
    assert len(calls) == 1
    if name == 'audio_transcribe' or name.startswith('video_'):
        assert calls[0]['tool'] == tool
    if name == 'audio_transcribe':
        assert calls[0]['modelConfigIds'] == {'audio.transcribe': arguments['modelConfigId']}
    if name == 'video_mask_composite':
        assert calls[0]['sourceAssetIds'] == sources
    if name == 'video_structure_reference':
        assert calls[0]['parameters']['output'] == 'subject-depth'
    await gateway.close()


@pytest.mark.anyio
async def test_audio_transcribe_retries_invalid_model_by_omitting_it(gateway):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Media task tool'})))
    projects.open(run.project_id, run.session)

    args = {'taskId': str(uuid4()), 'sourceAssetId': str(uuid4())}
    submit = AsyncMock(return_value={'id': args['taskId'], 'tool': 'audio-transcribe', 'status': 'queued'})
    gateway.business.generation = SimpleNamespace(tool_tasks=SimpleNamespace(submit=submit))

    rejected = await gateway.call('task', 'audio_transcribe', {**args, 'modelConfigId': 'invalid-uuid'})
    assert rejected.error
    submit.assert_not_called()

    accepted = await gateway.call('task', 'audio_transcribe', args)
    assert accepted.error is None, accepted.value
    assert submit.call_args.args[1]['modelConfigIds'] == {}
    assert (await gateway.call('task', 'audio_transcribe', args)).value == accepted.value
    conflict = await gateway.call('task', 'audio_transcribe', {**args, 'modelConfigId': str(uuid4())})
    assert conflict.value['code'] == 'command_conflict'
    submit.assert_awaited_once()
    await gateway.close()


@pytest.mark.anyio
async def test_task_service_failure_keeps_id_bound(tmp_path_factory):
    for failure_kind in ['value', 'key', 'validation']:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        await check_task_service_failure_keeps_id_bound(gateway, failure_kind)


async def check_task_service_failure_keeps_id_bound(gateway, failure_kind):
    from types import SimpleNamespace
    from pydantic import TypeAdapter

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Media task tool'})))
    projects.open(run.project_id, run.session)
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
async def test_new_tool_input_validation_releases_id(tmp_path_factory):
    for name, arguments in [
        ('motion_inspect', {'editorId': 'invalid-uuid'}),
        ('motion_inspect', {'editorId': str(uuid4()), 'times': ['invalid']}),
        ('motion_inspect', {'editorId': str(uuid4()), 'frameIndices': ['invalid']}),
        ('motion_inspect', {'editorId': str(uuid4()), 'range': ['invalid', 1]}),
        ('motion_inspect', {'editorId': str(uuid4()), 'count': 'invalid'}),
        ('motion_inspect', {'editorId': str(uuid4()), 'seamAt': 'invalid'}),
        ('motion_inspect', {'editorId': str(uuid4()), 'times': [None]}),
        ('motion_inspect', {'editorId': str(uuid4()), 'frameIndices': 4}),
        ('motion_inspect', {'editorId': str(uuid4()), 'count': {}}),
        ('motion_inspect', {'editorId': str(uuid4()), 'targets': 1}),
        ('motion_render', {'editorId': 'invalid-uuid', 'path': 'render.mp4'}),
        ('motion_render', {'publishItemId': 'invalid-uuid'}),
        ('motion_render', {'operationId': 'invalid-uuid', 'publishItemId': str(uuid4())}),
        ('motion_render', {'operationId': [], 'editorId': str(uuid4()), 'path': 'render.mp4'}),
        ('motion_render', {'operationId': None, 'publishItemId': str(uuid4())}),
        ('motion_render', {'editorId': [], 'publishItemId': str(uuid4())}),
        ('motion_render', {'publishItemId': False, 'editorId': str(uuid4()), 'path': 'render.mp4'}),
        ('motion_render', {'editorId': str(uuid4())}),
        ('motion_render', {'path': 'render.mp4'}),
        ('motion_render', {'editorId': str(uuid4()), 'path': 'render.mp4', 'timeout': {}}),
        ('asset_download', {'assetId': 'invalid-uuid', 'revision': 1, 'path': 'original.png'}),
        ('read_project', {'view': 'invalid'}),
        ('read_project', {'itemIds': 'invalid'}),
        ('read_project', {'itemIds': ['invalid-uuid']}),
        ('read_project', {'itemIds': [str(uuid4())] * 2}),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        gateway.execution_directory = tmp_path
        invalid = await gateway.call('invalid', name, arguments)
        assert invalid.error and invalid.release_id
        assert 'invalid' not in gateway.calls
        await gateway.close()


@pytest.mark.anyio
async def test_motion_skill_input_allows_corrected_retry(tmp_path_factory):
    for arguments in [
        {'name': 'missing-skill'}, {'name': 'motion-director', 'file': '../SKILL.md'},
        {'name': 'motion-director', 'file': 'missing-guide.md'},
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        invalid = await gateway.call('skill', 'motion_skill_read', arguments)
        assert invalid.error and invalid.release_id
        assert 'skill' not in gateway.calls
        corrected = await gateway.call('skill', 'motion_skill_read', {'name': 'motion-director'})
        assert corrected.error is None and corrected.value['ok'] is True
        conflict = await gateway.call('skill', 'motion_skill_read', arguments)
        assert conflict.value['code'] == 'command_conflict'
        await gateway.close()


@pytest.mark.anyio
async def test_motion_skill_read_error_keeps_original_id(tmp_path_factory):
    for operation, file in [
        ('open', 'guide.md'), ('stat', 'guide.md'), ('open', 'SKILL.md'),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        with pytest.MonkeyPatch.context() as monkeypatch:
            await check_motion_skill_read_error_keeps_original_id(gateway, tmp_path, monkeypatch, operation, file)


async def check_motion_skill_read_error_keeps_original_id(gateway, tmp_path, monkeypatch, operation, file):
    import errno
    from pathlib import Path
    from opendirector.application.motion import motion_skills
    from opendirector.domain.creation.contract_messages import contract_text

    skill = tmp_path / 'director'
    skill.mkdir()
    contents = {'SKILL.md': 'Director', 'guide.md': 'Guide'}
    for filename, content in contents.items():
        (skill / filename).write_text(content, encoding='utf-8')
    resource = skill / file
    monkeypatch.setattr(motion_skills, 'motion_skills_roots', lambda: [('user', tmp_path)])

    original = getattr(Path, operation)
    attempts = []

    def fail_read(path, *args, **kwargs):
        if path == resource:
            attempts.append(path)
            raise OSError(errno.EBADF, 'read failed')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, operation, fail_read)
    args = {'name': 'director', 'file': file}
    assert motion_skills.read_motion_skill('director', file) == {'ok': False, 'error': 'Failed to read skill file.'}
    message = contract_text('motion_skill_invalid', **args)
    with pytest.raises(ProjectError) as failure:
        motion_skills.get_motion_skill_or_raise('director', file)
    assert (failure.value.status, failure.value.code, str(failure.value)) == (422, 'motion_skill_invalid', message)
    first = await gateway.call('skill', 'motion_skill_read', args)
    assert first.error and not first.release_id
    assert first.value == {'error': message, 'code': 'motion_skill_invalid'}
    if operation == 'open':
        assert attempts == [resource] * 3
    else:
        assert len(attempts) >= 3

    monkeypatch.setattr(Path, operation, original)
    replay = await gateway.call('skill', 'motion_skill_read', args)
    assert replay.value == first.value
    conflict = await gateway.call('skill', 'motion_skill_read', {'name': 'director'})
    assert conflict.value['code'] == 'command_conflict'
    fresh = await gateway.call('fresh', 'motion_skill_read', args)
    assert fresh.value['content'] == contents[file]
    await gateway.close()


@pytest.mark.anyio
async def test_motion_skill_root_resolution_error_keeps_original_id(gateway, tmp_path, monkeypatch):
    from pathlib import Path
    from opendirector.application.motion import motion_skills

    monkeypatch.setattr(motion_skills, 'data_root', lambda: tmp_path)
    monkeypatch.setattr(motion_skills, 'SOURCE_ROOT', tmp_path / 'workspace-source')
    root = tmp_path / '.opendirector' / 'motion-skills'
    skill = root / 'director'
    skill.mkdir(parents=True)
    (skill / 'SKILL.md').write_text('Director', encoding='utf-8')
    original = Path.resolve

    def fail_root_resolution(path, *args, **kwargs):
        if path == root:
            raise PermissionError('private root path')
        return original(path, *args, **kwargs)

    args = {'name': 'director'}
    with monkeypatch.context() as io:
        io.setattr(Path, 'resolve', fail_root_resolution)
        assert motion_skills.read_motion_skill('director') == {'ok': False, 'error': 'Failed to read skill file.'}
        first = await gateway.call('skill', 'motion_skill_read', args)
        assert first.error and not first.release_id
        assert first.value['code'] == 'motion_skill_invalid' and 'private root path' not in first.error

    assert (await gateway.call('skill', 'motion_skill_read', args)).value == first.value
    fresh = await gateway.call('fresh', 'motion_skill_read', args)
    assert fresh.error is None and fresh.value['content'] == 'Director'
    await gateway.close()


@pytest.mark.anyio
async def test_motion_skill_incomplete_discovery_keeps_original_id(tmp_path_factory):
    for operation, other_name in [
        ('open', 'other'), ('stat', 'Director'), ('iterdir', 'Director'),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        with pytest.MonkeyPatch.context() as monkeypatch:
            await check_motion_skill_incomplete_discovery_keeps_original_id(gateway, tmp_path, monkeypatch, operation, other_name)


async def check_motion_skill_incomplete_discovery_keeps_original_id(gateway, tmp_path, monkeypatch, operation, other_name):
    import errno
    from pathlib import Path
    from opendirector.application.motion import motion_skills

    roots = [('user', tmp_path / 'user'), ('builtin', tmp_path / 'builtin')]
    monkeypatch.setattr(motion_skills, 'motion_skills_roots', lambda: roots)
    for (source, root), name in zip(roots, ('Director', other_name)):
        folder = root / 'package'
        folder.mkdir(parents=True)
        (root / 'README.md').write_text('Catalog notes', encoding='utf-8')
        (folder / 'SKILL.md').write_text(f'---\nname: {name}\n---\n{source}', encoding='utf-8')
    args = {'name': 'Director'}
    listed = await gateway.call('list', 'motion_skills', {})
    assert listed.value['skills'][0]['name'] == 'Director'

    blocked = roots[0][1] if operation == 'iterdir' else roots[0][1] / 'package' / 'SKILL.md'
    original = getattr(Path, operation)

    def fail_discovery(path, *args, **kwargs):
        if path == blocked:
            raise OSError(errno.EBADF, 'catalog read failed')
        return original(path, *args, **kwargs)

    with monkeypatch.context() as io:
        io.setattr(Path, operation, fail_discovery)
        partial = await gateway.call('partial-list', 'motion_skills', {})
        assert [(item['name'], item['source']) for item in partial.value['skills']] == [(other_name, 'builtin')]
        first = await gateway.call('skill', 'motion_skill_read', args)
        assert first.error and not first.release_id
        assert first.value['code'] == 'motion_skill_invalid'

    assert (await gateway.call('skill', 'motion_skill_read', args)).value == first.value
    conflict = await gateway.call('skill', 'motion_skill_read', {**args, 'file': 'SKILL.md'})
    assert conflict.value['code'] == 'command_conflict'
    fresh = await gateway.call('fresh', 'motion_skill_read', args)
    assert fresh.value['source'] == 'user' and fresh.value['content'].endswith('user')
    await gateway.close()


@pytest.mark.anyio
async def test_motion_skill_read_matches_partial_catalog_within_root(tmp_path_factory):
    for earlier_name in ['unrelated', 'healthy']:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        with pytest.MonkeyPatch.context() as monkeypatch:
            await check_motion_skill_read_matches_partial_catalog_within_root(gateway, tmp_path, monkeypatch, earlier_name)


async def check_motion_skill_read_matches_partial_catalog_within_root(gateway, tmp_path, monkeypatch, earlier_name):
    from pathlib import Path
    from opendirector.application.motion import motion_skills

    monkeypatch.setattr(motion_skills, 'motion_skills_roots', lambda: [('user', tmp_path)])
    earlier = tmp_path / 'a-other' / 'SKILL.md'
    later = tmp_path / 'z-target' / 'SKILL.md'
    for path, name, content in [(earlier, earlier_name, 'Earlier'), (later, 'healthy', 'Later')]:
        path.parent.mkdir()
        path.write_text(f'---\nname: {name}\ndescription: {content}\n---\n{content}', encoding='utf-8')
    original = Path.read_text

    def fail_earlier(path, *args, **kwargs):
        if path == earlier:
            raise PermissionError('unreadable manifest')
        return original(path, *args, **kwargs)

    args = {'name': 'healthy'}
    with monkeypatch.context() as io:
        io.setattr(Path, 'read_text', fail_earlier)
        partial = await gateway.call('partial-list', 'motion_skills', {})
        assert [(item['name'], item['description']) for item in partial.value['skills']] == [('healthy', 'Later')]
        first = await gateway.call('skill', 'motion_skill_read', args)
        assert first.error is None and first.value['content'].endswith('Later')

    restored = await gateway.call('restored-list', 'motion_skills', {})
    assert (await gateway.call('skill', 'motion_skill_read', args)).value == first.value
    fresh = await gateway.call('fresh', 'motion_skill_read', args)
    selected = next(item for item in restored.value['skills'] if item['name'] == 'healthy')
    expected = 'Earlier' if earlier_name == 'healthy' else 'Later'
    assert selected['description'] == expected
    assert fresh.error is None and fresh.value['content'].endswith(expected)
    await gateway.close()


@pytest.mark.anyio
async def test_motion_skill_incomplete_discovery_preserves_exact_match_priority(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_motion_skill_incomplete_discovery_preserves_exact_match_priority(gateway, tmp_path, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_motion_input_retry_preserves_committed_document_and_tracking(gateway, tmp_path, monkeypatch)


async def check_motion_skill_incomplete_discovery_preserves_exact_match_priority(gateway, tmp_path, monkeypatch):
    from pathlib import Path
    from opendirector.application.motion import motion_skills

    monkeypatch.setattr(motion_skills, 'motion_skills_roots', lambda: [('user', tmp_path)])
    for folder_name, name in [('a-first', 'Director'), ('z-last', 'director')]:
        folder = tmp_path / folder_name
        folder.mkdir()
        (folder / 'SKILL.md').write_text(f'---\nname: {name}\n---\n{name}', encoding='utf-8')
    original = Path.read_text

    def fail_last(path, *args, **kwargs):
        if path.parent.name == 'z-last':
            raise PermissionError('unreadable manifest')
        return original(path, *args, **kwargs)

    with monkeypatch.context() as io:
        io.setattr(Path, 'read_text', fail_last)
        exact = await gateway.call('exact', 'motion_skill_read', {'name': 'Director'})
        assert exact.value['content'].endswith('Director')
        uncertain = await gateway.call('uncertain', 'motion_skill_read', {'name': 'director'})
        assert uncertain.error and not uncertain.release_id
    fallback = await gateway.call('fallback', 'motion_skill_read', {'name': 'DIRECTOR'})
    assert fallback.value == exact.value
    await gateway.close()


async def check_motion_input_retry_preserves_committed_document_and_tracking(gateway, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from opendirector.application.creation.creation_canvas import CreationCanvas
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
    for invalid_args in ({'operationId': 'invalid'}, {'operationId': []}, {'operationId': None}, {'operationId': ''},
                         {'width': 321}, {'patches': 'invalid'}):
        invalid = await gateway.call('edit', 'motion_edit', {**arguments, **invalid_args})
        assert invalid.error and invalid.release_id
        assert 'edit' not in gateway.calls
        assert not projects.snapshot(run.project_id).editorDocuments
    for content in ('not-json', '{}'):
        (tmp_path / 'patches.json').write_text(content)
        invalid = await gateway.call('edit', 'motion_edit', {**arguments, 'patchesPath': 'patches.json'})
        assert invalid.error and invalid.release_id
        assert not projects.snapshot(run.project_id).editorDocuments
    with monkeypatch.context() as before_query:
        query = AsyncMock(side_effect=AssertionError('invalid input reached the document query'))
        before_query.setattr(CreationCanvas, 'query', query)
        editor = str(uuid4())
        for invalid_args, code in (
            ({'action': 'set_theme', 'create': True}, 'motion_create_action'),
            ({**arguments, 'x': 10}, 'motion_position_required'),
            ({'action': 'set_theme'}, 'motion_editor_required'),
            ({'action': 'set_theme', 'editorId': editor}, 'version_required'),
            ({'action': 'set_theme', 'editorId': editor, 'expectedVersion': 'invalid'}, 'motion_version_invalid'),
        ):
            invalid = await gateway.call('edit', 'motion_edit', invalid_args)
            assert invalid.value['code'] == code and invalid.release_id
        query.assert_not_called()
    assert not projects.snapshot(run.project_id).editorDocuments
    for theme, code in (({'unknownField': '#fff'}, 'motion_theme_fields'),
                        ({'accentColor': 'definitely-not-a-color'}, 'motion_theme_color')):
        invalid = await gateway.call('edit', 'motion_edit', {**arguments, 'theme': theme})
        assert invalid.value['code'] == code and invalid.release_id
        assert not projects.snapshot(run.project_id).editorDocuments
    arguments['theme'] = {'accentColor': '#abcdef'}
    operation_id = str(uuid4())
    arguments['operationId'] = operation_id
    created = await gateway.call('edit', 'motion_edit', arguments)
    assert created.error is None and created.value['status'] == 'applied'
    assert created.value['commandId'] == operation_id
    assert not created.release_id
    editor_id = created.value['editorId']
    assert run.edited_documents == {editor_id: 1}
    assert (await gateway.call('edit', 'motion_edit', arguments)).value == created.value
    conflict = await gateway.call('edit', 'motion_edit', {**arguments, 'duration': 10})
    assert conflict.value['code'] == 'command_conflict'
    assert [str(doc.id) for doc in projects.snapshot(run.project_id).editorDocuments] == [editor_id]
    future = {'action': 'set_theme', 'editorId': editor_id, 'expectedRevision': 2, 'accentColor': '#abcdef'}
    stale = await gateway.call('future', 'motion_edit', future)
    assert stale.value['code'] == 'revision_conflict' and not stale.release_id
    assert (await gateway.call('future', 'motion_edit', future)).value == stale.value
    current = {**future, 'expectedRevision': 1}
    assert (await gateway.call('future', 'motion_edit', current)).value['code'] == 'command_conflict'
    with_theme = {**current, 'accentColor': '#123456'}
    empty = {key: value for key, value in with_theme.items() if key != 'accentColor'}
    rejected = await gateway.call('set-theme', 'motion_edit', empty)
    assert rejected.value['code'] == 'motion_theme_empty' and rejected.release_id
    assert projects.snapshot(run.project_id).editorDocuments[0].revision == 1
    changed = await gateway.call('set-theme', 'motion_edit', with_theme)
    assert changed.error is None and changed.value['revision'] == 2
    assert (await gateway.call('set-theme', 'motion_edit', with_theme)).value == changed.value
    assert (await gateway.call('set-theme', 'motion_edit', empty)).value['code'] == 'command_conflict'

    renewals_before_reads = len(renewed)
    with monkeypatch.context() as before_query:
        query = AsyncMock(side_effect=AssertionError('invalid input reached the scene query'))
        before_query.setattr(CreationCanvas, 'query', query)
        for invalid_args in ({'editorId': 'invalid'}, {'revision': 'invalid'}, {'revision': 0}, {'revision': {}},
                             {'scriptOffset': 'invalid'}, {'scriptLimit': 'invalid'}, {'scriptOffset': []},
                             {'sections': 1}):
            invalid = await gateway.call('scene', 'motion_scene', {'editorId': editor_id, **invalid_args})
            assert invalid.error and invalid.release_id
            assert 'scene' not in gateway.calls
        query.assert_not_called()
    scene = await gateway.call('scene', 'motion_scene', {'editorId': editor_id})
    assert scene.error is None and scene.value['editorId'] == editor_id
    assert scene.value['revision'] == 2
    conflict = await gateway.call('scene', 'motion_scene', {'editorId': editor_id, 'includeSource': True})
    assert conflict.value['code'] == 'command_conflict'
    assert len(renewed) == renewals_before_reads
    await gateway.close()


@pytest.mark.anyio
async def test_motion_host_validation_failure_keeps_call_id_bound(tmp_path_factory):
    for failure_owner in ['renew_agent_turn_lease', '_execution_work_dir']:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        with pytest.MonkeyPatch.context() as monkeypatch:
            await check_motion_host_validation_failure_keeps_call_id_bound(gateway, tmp_path, monkeypatch, failure_owner)


async def check_motion_host_validation_failure_keeps_call_id_bound(gateway, tmp_path, monkeypatch, failure_owner):
    from pydantic import TypeAdapter

    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Motion storage failure'})))
    projects.open(run.project_id, run.session)
    gateway.execution_directory = tmp_path
    (tmp_path / 'input.html').write_text('<div data-clip-id="hero" data-track="text">Hello</div>')
    args = {'action': 'save_files', 'htmlPath': 'input.html'}
    bad_calls = []

    def fail_validation(*args, **kwargs):
        bad_calls.append(args)
        TypeAdapter(int).validate_python('invalid stored data', strict=True)

    with monkeypatch.context() as failing:
        owner = projects if failure_owner == 'renew_agent_turn_lease' else gateway.business
        failing.setattr(owner, failure_owner, fail_validation)
        failed = await gateway.call('edit', 'motion_edit', args)
    assert failed.error and not failed.release_id
    assert not projects.snapshot(run.project_id).editorDocuments
    assert (await gateway.call('edit', 'motion_edit', args)).value == failed.value
    changed = {**args, 'duration': 3}
    assert (await gateway.call('edit', 'motion_edit', changed)).value['code'] == 'command_conflict'
    assert len(bad_calls) == 1
    fresh = await gateway.call('fresh', 'motion_edit', changed)
    assert fresh.error is None and fresh.value['status'] == 'applied'
    await gateway.close()


@pytest.mark.anyio
async def test_motion_failure_after_write_keeps_call_id_bound(tmp_path_factory):
    for failure_type in [ValueError, FileNotFoundError, ValidationError]:
        tmp_path = tmp_path_factory.mktemp('case')
        gateway = make_gateway_case(tmp_path)
        with pytest.MonkeyPatch.context() as monkeypatch:
            await check_motion_failure_after_write_keeps_call_id_bound(gateway, monkeypatch, failure_type)


async def check_motion_failure_after_write_keeps_call_id_bound(gateway, monkeypatch, failure_type):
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
        if failure_type is ValidationError:
            TypeAdapter(int).validate_python('invalid receipt', strict=True)
        raise failure_type('Failure after motion write')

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


@pytest.fixture
async def saved_motion(gateway, tmp_path):
    run, projects = gateway.run, gateway.business.projects
    projects.execute(parse_command(dict(type='project.create', projectId=run.project_id,
        commandId=uuid4(), payload={'name': 'Motion output'})))
    projects.open(run.project_id, run.session)
    gateway.execution_directory = tmp_path
    created = await gateway.call('edit', 'motion_edit', {
        'action': 'save_files', 'x': 0, 'y': 0, 'html': '<div data-clip-id="hero" data-track="text">Hello</div>'})
    assert created.error is None
    return created.value


@pytest.fixture
def motion_inspect_args(saved_motion):
    return {'editorId': saved_motion['editorId'], 'outputDir': 'sheets'}


@pytest.mark.anyio
async def test_motion_edit_retries_invalid_action_input_but_keeps_document_failures_bound(gateway, saved_motion, tmp_path):
    fields = {'editorId': saved_motion['editorId'], 'expectedRevision': 1}
    projects, run = gateway.business.projects, gateway.run
    before = projects.snapshot(run.project_id)
    (tmp_path / '[]').write_text('<div data-clip-id="unexpected">Unintended file</div>')
    for args, code in (
        ({'action': 'save_files', 'html': ' '}, 'motion_html_empty'),
        ({'action': 'save_files', 'htmlPath': []}, None),
        ({'action': 'upsert_clip', 'clipId': 'hero'}, 'motion_upsert_args_invalid'),
        ({'action': 'patch_clips', 'patches': []}, 'motion_patches_empty'),
        ({'action': 'remove_clips', 'ids': [' ']}, 'motion_ids_empty'),
        ({'action': 'patch_script'}, 'motion_patch_args_invalid'),
        ({'action': 'patch_css'}, 'motion_patch_args_invalid'),
    ):
        denied = await gateway.call('patch', 'motion_edit', {**fields, **args})
        assert denied.error and denied.release_id
        if code:
            assert denied.value['code'] == code
        assert projects.snapshot(run.project_id) == before

    absent = {**fields, 'action': 'patch_css', 'find': 'a selector absent from stored CSS', 'replace': '#hero'}
    denied = await gateway.call('absent', 'motion_edit', absent)
    assert denied.value['code'] == 'motion_find_not_found' and not denied.release_id
    assert (await gateway.call('absent', 'motion_edit', absent)).value == denied.value
    fix = {**fields, 'action': 'patch_css', 'css': '[data-clip-id="hero"] {color: red}'}
    assert (await gateway.call('absent', 'motion_edit', fix)).value['code'] == 'command_conflict'
    accepted = await gateway.call('patch', 'motion_edit', fix)
    assert accepted.error is None and accepted.value['revision'] == 2
    assert (await gateway.call('patch', 'motion_edit', fix)).value == accepted.value
    assert (await gateway.call('patch', 'motion_edit', {**fix, 'css': ''})).value['code'] == 'command_conflict'
    assert projects.snapshot(run.project_id).editorDocuments[0].revision == 2
    await gateway.close()


@pytest.mark.anyio
async def test_motion_clip_retry_distinguishes_malformed_fields_from_document_state(gateway, saved_motion):
    fields = {'action': 'patch_clips', 'editorId': saved_motion['editorId'], 'expectedRevision': 1}
    project_id = gateway.run.project_id
    projects = gateway.business.projects
    before = projects.snapshot(project_id)
    for patch in ({'id': 'hero', 'align': []}, {'id': 'hero', 'fit': {}},
                  {'id': 'hero', 'rotation': 10 ** 400}, {'id': ['hero'], 'align': 'center'},
                  {'id': 'hero', 'color': []}, {'id': 'hero', 'unknownField': 1},
                  {'id': 'hero', 'start': 2, 'end': 1}, {'id': 'hero', 'fontFamily': 'A\x00B'}):
        rejected = await gateway.call('patch-fields', 'motion_edit', {**fields, 'patches': [patch]})
        assert rejected.value['code'] == 'motion_edit_failed' and rejected.release_id
        assert projects.snapshot(project_id) == before

    correct = {**fields, 'patches': [{'id': 'hero', 'align': 'center', 'locked': True}]}
    missing = {**fields, 'patches': [{'id': 'absent', 'align': 'center'}]}
    rejected = await gateway.call('missing-clip', 'motion_edit', missing)
    assert rejected.value['code'] == 'motion_clip_not_found' and not rejected.release_id
    assert (await gateway.call('missing-clip', 'motion_edit', correct)).value['code'] == 'command_conflict'
    mixed = {**missing, 'patches': [*missing['patches'], {'id': 'hero', 'align': []}]}
    rejected = await gateway.call('mixed', 'motion_edit', mixed)
    assert rejected.value['code'] == 'motion_edit_failed' and not rejected.release_id

    accepted = await gateway.call('patch-fields', 'motion_edit', correct)
    assert accepted.error is None and accepted.value['revision'] == 2
    assert (await gateway.call('patch-fields', 'motion_edit', correct)).value == accepted.value
    assert (await gateway.call('patch-fields', 'motion_edit', missing)).value['code'] == 'command_conflict'
    locked = {**fields, 'expectedRevision': 2, 'patches': [{'id': 'hero', 'align': []}]}
    rejected = await gateway.call('locked-clip', 'motion_edit', locked)
    assert rejected.value['code'] == 'role_restricted' and not rejected.release_id
    assert (await gateway.call('locked-clip', 'motion_edit', {**locked, 'unlock': True})).value['code'] == 'command_conflict'
    assert projects.snapshot(project_id).editorDocuments[0].revision == 2
    await gateway.close()


@pytest.mark.anyio
async def test_motion_script_retry_distinguishes_caller_source_from_validator_and_saved_source(gateway, saved_motion, monkeypatch):
    import shutil
    from subprocess import CompletedProcess
    from unittest.mock import Mock
    from opendirector.application.motion import motion_web_edit

    html = '<div data-clip-id="second">New Motion document</div>'
    fields = {'action': 'save_files', 'html': html}
    projects, project_id = gateway.business.projects, gateway.run.project_id
    before = projects.snapshot(project_id)
    invalid_scripts = ['const time = Date.now();', '(ctx) => { const t = ctx.t; }']
    if shutil.which('node'):
        invalid_scripts.append('const t = (;')
    for script in invalid_scripts:
        rejected = await gateway.call('create-script', 'motion_edit', {**fields, 'script': script})
        assert rejected.value['code'] == 'motion_script_invalid' and rejected.release_id
        assert projects.snapshot(project_id) == before

    accepted = await gateway.call('create-script', 'motion_edit', {**fields, 'script': 'const t = ctx.t;'})
    assert accepted.error is None and accepted.value['revision'] == 1
    assert (await gateway.call('create-script', 'motion_edit', {**fields, 'script': 'const t = ctx.t;'})).value == accepted.value
    assert (await gateway.call('create-script', 'motion_edit', fields)).value['code'] == 'command_conflict'

    patch = {'action': 'patch_script', 'editorId': saved_motion['editorId'], 'expectedRevision': 1}
    rejected = await gateway.call('replace-script', 'motion_edit', {**patch, 'script': 'const t = Date.now();'})
    assert rejected.value['code'] == 'motion_script_invalid' and rejected.release_id
    accepted = await gateway.call('replace-script', 'motion_edit', {**patch, 'script': 'const t = ctx.t;'})
    assert accepted.error is None and accepted.value['revision'] == 2

    derived = {**patch, 'expectedRevision': 2, 'find': 'ctx.t', 'replace': 'Date.now()'}
    rejected = await gateway.call('derived', 'motion_edit', derived)
    assert rejected.value['code'] == 'motion_script_invalid' and not rejected.release_id
    assert (await gateway.call('derived', 'motion_edit', derived)).value == rejected.value
    assert (await gateway.call('derived', 'motion_edit', {**derived, 'replace': 'ctx.progress'})).value['code'] == 'command_conflict'

    checker = Mock(return_value=CompletedProcess(['node'], -9, '', ''))
    with monkeypatch.context() as broken_checker:
        broken_checker.setattr(motion_web_edit.shutil, 'which', lambda _: 'node')
        broken_checker.setattr(motion_web_edit.subprocess, 'run', checker)
        failed = await gateway.call('validator-failed', 'motion_edit', {**fields, 'script': 'const t = ctx.t;'})
    checker.assert_called_once()
    assert failed.value['code'] == 'motion_script_invalid' and not failed.release_id
    assert (await gateway.call('validator-failed', 'motion_edit', fields)).value['code'] == 'command_conflict'
    assert sorted(doc.revision for doc in projects.snapshot(project_id).editorDocuments) == [1, 2]

    original = next(doc for doc in projects.snapshot(project_id).editorDocuments if str(doc.id) == saved_motion['editorId'])
    inherited = original.model_dump(mode='json')
    inherited['data']['web']['script'] = 'const t = Date.now();'
    prior = {'objectType': 'editor_document', 'id': str(original.id), 'revision': original.revision}
    stored = projects.execute(parse_command(dict(type='editor.save', projectId=project_id, commandId=uuid4(),
        expectedVersions=[prior], payload={'document': inherited})), session=gateway.run.session)
    assert stored.status == 'applied'
    replace = {**fields, 'editorId': str(original.id), 'expectedRevision': original.revision + 1}
    denied = await gateway.call('inherited', 'motion_edit', replace)
    assert denied.value['code'] == 'motion_script_invalid' and not denied.release_id
    clean = {**replace, 'script': ''}
    assert (await gateway.call('inherited', 'motion_edit', clean)).value['code'] == 'command_conflict'
    assert (await gateway.call('fresh-replacement', 'motion_edit', clean)).value['status'] == 'applied'
    await gateway.close()


@pytest.mark.anyio
async def test_motion_inspect_retries_rejected_output_directory(gateway, motion_inspect_args, tmp_path, monkeypatch):
    from unittest.mock import Mock
    from opendirector.application.motion import motion_web_render

    inspect = Mock(return_value={'ok': True})
    monkeypatch.setattr(motion_web_render, 'inspect_web_motion_frames', inspect)
    outside = {**motion_inspect_args, 'outputDir': '../outside'}
    denied = await gateway.call('outside', 'motion_inspect', outside)
    assert denied.value['code'] == 'operation_rejected' and not denied.release_id
    conflict = await gateway.call('outside', 'motion_inspect', motion_inspect_args)
    assert conflict.value['code'] == 'command_conflict'

    wrong_type = await gateway.call('inspect', 'motion_inspect', {**motion_inspect_args, 'outputDir': []})
    assert wrong_type.error and wrong_type.release_id
    assert not (tmp_path / '[]').exists()
    (tmp_path / 'file').touch()
    invalid = {**motion_inspect_args, 'outputDir': 'file'}
    rejected = await gateway.call('inspect', 'motion_inspect', invalid)
    assert rejected.value['code'] == 'invalid_input'
    inspect.assert_not_called()
    corrected = await gateway.call('inspect', 'motion_inspect', motion_inspect_args)
    assert corrected.value == {'ok': True}
    assert (tmp_path / 'sheets').is_dir()
    assert (await gateway.call('inspect', 'motion_inspect', motion_inspect_args)).value == corrected.value
    assert (await gateway.call('inspect', 'motion_inspect', invalid)).value['code'] == 'command_conflict'
    inspect.assert_called_once()
    await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('failure_at', ['render', 'output'])
async def test_motion_inspect_keeps_post_dispatch_input_failure_bound(gateway, motion_inspect_args, tmp_path, monkeypatch, failure_at):
    from unittest.mock import Mock
    from opendirector.application.motion import motion_web_render

    def inspect_frames(**kwargs):
        if failure_at == 'render':
            raise ProjectError('Inspection failed', code='invalid_input')
        (tmp_path / 'sheets').touch()
        return {'ok': True}

    inspect = Mock(side_effect=inspect_frames)
    monkeypatch.setattr(motion_web_render, 'inspect_web_motion_frames', inspect)
    failure = await gateway.call('inspect', 'motion_inspect', motion_inspect_args)
    assert failure.value['code'] == 'invalid_input' and not failure.release_id
    assert (await gateway.call('inspect', 'motion_inspect', motion_inspect_args)).value == failure.value
    changed = {**motion_inspect_args, 'outputDir': 'other'}
    assert (await gateway.call('inspect', 'motion_inspect', changed)).value['code'] == 'command_conflict'
    inspect.assert_called_once()
    await gateway.close()


@pytest.fixture
def motion_renderer(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from opendirector.application.motion import motion_web_render

    rendered = tmp_path / 'renderer-output.mp4'
    rendered.write_bytes(b'rendered output')
    manager = Mock()
    manager.start_job.return_value = {'jobId': 'render-job', 'status': 'done'}
    manager.get_video_path.return_value = rendered
    monkeypatch.setattr(motion_web_render, 'motion_web_render_manager', manager)
    return manager


@pytest.mark.anyio
async def test_motion_render_retries_occupied_export_path(gateway, saved_motion, motion_renderer, tmp_path):
    original = tmp_path / 'occupied.mp4'
    original.write_bytes(b'original file')
    arguments = {'editorId': saved_motion['editorId'], 'path': original.name}
    wrong_type = await gateway.call('export', 'motion_render', {**arguments, 'path': []})
    assert wrong_type.error and wrong_type.release_id
    assert not (tmp_path / '[]').exists()
    failed = await gateway.call('export', 'motion_render', arguments)
    assert failed.error and original.read_bytes() == b'original file'
    motion_renderer.start_job.assert_not_called()

    corrected = {**arguments, 'path': 'ready.mp4'}
    result = await gateway.call('export', 'motion_render', corrected)
    assert result.error is None, result.value
    assert result.value['path'] == str(tmp_path / 'ready.mp4')
    assert (tmp_path / 'ready.mp4').read_bytes() == b'rendered output'
    assert original.read_bytes() == b'original file'
    assert (await gateway.call('export', 'motion_render', corrected)).value == result.value
    conflict = await gateway.call('export', 'motion_render', arguments)
    assert conflict.value['code'] == 'command_conflict'
    motion_renderer.start_job.assert_called_once()
    await gateway.close()


@pytest.mark.anyio
async def test_motion_render_keeps_export_collision_after_start_bound(gateway, saved_motion, motion_renderer, tmp_path):
    output = tmp_path / 'racing.mp4'

    def start_job(**kwargs):
        output.write_bytes(b'other writer')
        return {'jobId': 'render-job', 'status': 'done'}

    motion_renderer.start_job.side_effect = start_job
    arguments = {'editorId': saved_motion['editorId'], 'path': output.name}
    failed = await gateway.call('export', 'motion_render', arguments)
    assert failed.error and not failed.release_id
    assert output.read_bytes() == b'other writer'
    assert (await gateway.call('export', 'motion_render', arguments)).value == failed.value
    corrected = {**arguments, 'path': 'ready.mp4'}
    conflict = await gateway.call('export', 'motion_render', corrected)
    assert conflict.value['code'] == 'command_conflict'
    assert not (tmp_path / 'ready.mp4').exists()
    motion_renderer.start_job.assert_called_once()
    await gateway.close()


@pytest.mark.anyio
async def test_motion_render_keeps_publication_with_occupied_path_bound(gateway, saved_motion, motion_renderer, tmp_path):
    output = tmp_path / 'occupied.mp4'
    output.write_bytes(b'original')
    arguments = {'editorId': saved_motion['editorId'], 'publishItemId': saved_motion['itemId'], 'path': output.name}
    failed = await gateway.call('publish', 'motion_render', arguments)
    assert failed.error and str(output) in failed.error and not failed.release_id
    assert (await gateway.call('publish', 'motion_render', arguments)).value == failed.value
    changed = {**arguments, 'path': 'other.mp4'}
    conflict = await gateway.call('publish', 'motion_render', changed)
    assert conflict.value['code'] == 'command_conflict'
    assert output.read_bytes() == b'original'
    motion_renderer.start_job.assert_not_called()
    await gateway.close()


@pytest.mark.anyio
async def test_writer_barrier_cancellation_releases_waiting_readers():
    lock = _AsyncRWLock()
    order = []

    async def enter(context, name):
        async with context:
            order.append(name)

    async with lock.read_lock():
        writer = asyncio.create_task(enter(lock.write_lock(), 'write'))
        await asyncio.sleep(0)
        reader = asyncio.create_task(enter(lock.read_lock(), 'read'))
        await asyncio.sleep(0)
        assert order == []
        writer.cancel()
        await asyncio.gather(writer, return_exceptions=True)
        await asyncio.wait_for(reader, 1)
        assert order == ['read']
    async with lock.write_lock():
        reader = asyncio.create_task(enter(lock.read_lock(), 'after'))
        await asyncio.sleep(0)
        assert order == ['read']
    await reader
    assert order == ['read', 'after']


@pytest.mark.anyio
async def test_tool_keys_overlap_but_global_write_waits_for_both(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_tool_keys_overlap_but_global_write_waits_for_both(gateway, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    gateway = make_gateway_case(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        await check_independent_canvas_writes_overlap_at_project_dispatch(gateway, monkeypatch)


async def check_tool_keys_overlap_but_global_write_waits_for_both(gateway, monkeypatch):
    entered = asyncio.Queue()
    release = asyncio.Event()

    async def execute(*args, **kwargs):
        await entered.put(args[3])
        await release.wait()
        return {'status': 'accepted'}

    def update(key, target):
        return asyncio.create_task(gateway.call(key, 'execute_command', {
            'type': 'canvas.update', 'payload': {'itemId': target}}))

    monkeypatch.setattr(gateway.business, 'execute', execute)
    first, second = update('a', 'one'), update('b', 'two')
    assert {await asyncio.wait_for(entered.get(), 2) for _ in range(2)} == {'a', 'b'}
    duplicate = update('c', 'one')
    await asyncio.sleep(0.02)
    barrier = asyncio.create_task(gateway.call('d', 'execute_command', {'type': 'project.rename', 'payload': {}}))
    await asyncio.sleep(0.02)
    assert entered.empty()
    release.set()
    await asyncio.gather(first, second, duplicate, barrier)
    assert [entered.get_nowait(), entered.get_nowait()] == ['c', 'd']
    await gateway.close()


async def check_independent_canvas_writes_overlap_at_project_dispatch(gateway, monkeypatch):
    projects, run = gateway.business.projects, gateway.run
    pid = str(run.project_id)
    projects.execute(parse_command({
        'type': 'project.create', 'projectId': pid, 'commandId': uuid4(), 'payload': {'name': 'Parallel writes'},
    }))
    projects.open(run.project_id, run.session)
    entered, release = threading.Event(), threading.Event()
    execute = projects.execute

    def pause_first(command, **kwargs):
        if command.payload.item.title == 'First':
            entered.set()
            assert release.wait(10)
        return execute(command, **kwargs)

    def show(title):
        item = {'id': str(uuid4()), 'projectId': pid, 'kind': 'text', 'title': title, 'binding': {'role': 'empty'}}
        return gateway.call(title, 'execute_command', {'type': 'canvas.show', 'payload': {'item': item}})

    monkeypatch.setattr(projects, 'execute', pause_first)
    first = asyncio.create_task(show('First'))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        second = await asyncio.wait_for(show('Second'), 5)
        assert second.value['status'] == 'applied'
    finally:
        release.set()
        await gateway.close()
    assert (await first).value['status'] == 'applied'

"""Ask/Plan execution protocol through Core services and runtimes, without API scheduling."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import pytest

from opendirector.agent.context import RunContext
from opendirector.agent.decisions import (
    AskUserInput, DecisionAnswerSubmit, DecisionStore, PlanAdjustInput,
    PlanConfirmInput, UpdatePlanInput, step_operation_id,
)
from opendirector.agent.gateway import ToolGateway
from opendirector.agent.tools import AgentTools
from opendirector.domain.projects import ProjectError
from opendirector.domain.creation.commands import parse_command
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from test_creation_canvas_service import project, send  # noqa: F401

pytestmark = pytest.mark.cpu

SAMPLE_QUESTIONS = [{
    'id': 'duration', 'question': '视频成片的目标时长是多少？',
    'options': [{'id': '8s', 'label': '8 秒', 'impact': '标准节奏'}],
}]


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture
def draft_plan(project, agent_plan):
    projects, project_id, session = project
    tools = AgentTools(projects, None, ModelConfigs(projects.local.repository))

    def draft(steps=('Write storyboard',)):
        task = agent_plan(tools.decisions, 'Duration: 8 seconds', steps)
        return projects, tools, project_id, UUID(task['taskId']), session

    return draft


def claim_execution(store, project_id, task_id, session, revision=1, *, dispatch=True):
    claimed = store.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=revision))
    assert claimed['state'] == 'claimed'
    turn_id = UUID(claimed['continuationId'])
    if dispatch:
        store.mark_model_dispatched(project_id, task_id, turn_id)
    return turn_id


def save_duration_answer(store, project_id, task_id, session):
    question = store.record_question(project_id, task_id, 'ask-duration', AskUserInput(questions=SAMPLE_QUESTIONS))
    saved = store.submit_answer(project_id, session, question['decision']['requestId'], DecisionAnswerSubmit.model_validate({
        'answers': [{'questionId': 'duration', 'source': 'custom', 'customText': '12 seconds'}],
    }))
    return UUID(saved['continuationId'])


@pytest.mark.anyio
async def test_revision_between_journal_and_dispatch_cancels_old_write(draft_plan, monkeypatch):
    projects, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    turn_id = claim_execution(store, project_id, task_id, session)
    recorded = store.record_pending_write

    def adjust_after_reservation(*args, **kwargs):
        result = recorded(*args, **kwargs)
        assert not projects.snapshot(project_id).assets
        revised = store.adjust_plan(project_id, session, task_id, PlanAdjustInput(planRevision=1, prompt='Duration: 12 seconds'))
        assert revised['planRevision'] == 2 and revised['confirmedPlanRevision'] is None
        return result

    monkeypatch.setattr(store, 'record_pending_write', adjust_after_reservation)
    with pytest.raises(ProjectError) as refused:
        await tools.execute(project_id, turn_id, session, 'cli:old-write', 'execute_command', {
            'type': 'asset.writeText', 'payload': {'name': 'old.md', 'text': '8 seconds'},
        }, [], None, 'codex')
    assert refused.value.code == 'plan_confirmation_required'
    assert not projects.snapshot(project_id).assets
    assert store.get_task(project_id, task_id)['pendingWrites'] == []


@pytest.mark.anyio
async def test_changed_requirements_do_not_reuse_same_named_steps(draft_plan):
    projects, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    turn_id = claim_execution(store, project_id, task_id, session)
    task = store.get_task(project_id, task_id)
    original_id = step_operation_id(task, task['plan']['steps'][0])
    first = await tools.execute(project_id, turn_id, session, f'cli:{original_id}', 'execute_command', {
        'type': 'asset.writeText', 'payload': {'name': '8-second.md', 'text': '8 seconds'},
    }, [], None, 'codex')
    assert first['status'] == 'applied'
    revised = store.save_plan(project_id, turn_id, UpdatePlanInput(summary='Duration: 12 seconds', steps=['Write storyboard']))['task']
    revised_step = revised['plan']['steps'][0]
    assert revised_step['status'] == 'pending'
    assert step_operation_id(revised, revised_step) != original_id
    revised_turn = claim_execution(store, project_id, task_id, session, 2)
    second = await tools.execute(project_id, revised_turn, session, f'cli:{revised_step["operationId"]}', 'execute_command', {
        'type': 'asset.writeText', 'payload': {'name': '12-second.md', 'text': '12 seconds'},
    }, [], None, 'codex')
    assert second['status'] == 'applied'
    assert sorted(asset.name for asset in projects.snapshot(project_id).assets) == ['12-second.md', '8-second.md']


def test_delayed_adjustment_cannot_revoke_a_newer_confirmation(draft_plan):
    _, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    claim_execution(store, project_id, task_id, session)
    delayed = PlanAdjustInput(planRevision=1)
    store.adjust_plan(project_id, session, task_id, delayed)
    revised_turn = claim_execution(store, project_id, task_id, session, 2)
    with pytest.raises(ProjectError) as refused:
        store.adjust_plan(project_id, session, task_id, delayed)
    assert refused.value.code == 'plan_revision_stale'
    current = store.get_task(project_id, task_id)
    assert (current['stage'], current['confirmedPlanRevision'], current['executionContinuationId']) == (
        'executing', 2, str(revised_turn),
    )


def test_empty_continuation_cannot_make_old_plan_confirmable(draft_plan):
    _, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    continuation = save_duration_answer(store, project_id, task_id, session)
    store.claim_continuation(project_id, session, continuation)
    store.mark_model_dispatched(project_id, task_id, continuation)
    stopped = store.finalize_segment(project_id, continuation, reply_text='', segment_status='complete')
    assert stopped['stage'] == 'answer_saved' and stopped['planRevision'] == 1
    with pytest.raises(ProjectError) as refused:
        store.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=1))
    assert refused.value.code == 'plan_confirmation_required'
    retry = store.claim_continuation(project_id, session, continuation)
    assert retry['state'] == 'claimed'
    assert retry['decision']['answers'][0]['customText'] == '12 seconds'
    store.mark_model_dispatched(project_id, task_id, continuation)
    store.save_plan(project_id, continuation, UpdatePlanInput(summary='Duration: 12 seconds'))
    assert store.finalize_segment(project_id, continuation, reply_text='', segment_status='complete')['planRevision'] == 2
    claim_execution(store, project_id, task_id, session, 2)


@pytest.mark.parametrize('segment', ['execution', 'continuation'])
def test_restart_between_claim_and_model_dispatch_is_retryable(tmp_path, draft_plan, segment):
    _, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    if segment == 'execution':
        turn_id = claim_execution(store, project_id, task_id, session, dispatch=False)
    else:
        turn_id = save_duration_answer(store, project_id, task_id, session)
        store.claim_continuation(project_id, session, turn_id)

    restarted = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    state = restarted.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
    assert state['stage'] == ('waiting_confirmation' if segment == 'execution' else 'answer_saved')
    assert not state['pendingWrites'] and not state['acceptedReceipts']
    if segment == 'execution':
        assert claim_execution(restarted, project_id, task_id, session, dispatch=False) == turn_id
    else:
        assert restarted.claim_continuation(project_id, session, turn_id)['state'] == 'claimed'
    restarted.mark_model_dispatched(project_id, task_id, turn_id)
    after_dispatch = DecisionStore(CreationProjects(LocalProjects(tmp_path))).public_state(project_id, uuid5(project_id, 'assistant'))
    assert after_dispatch['tasks'][0]['stage'] == 'status_unknown'


@pytest.mark.anyio
@pytest.mark.parametrize('finish_segment', [False, True])
async def test_known_revision_rejection_allows_adjustment_and_retry(draft_plan, finish_segment):
    projects, tools, project_id, task_id, session = draft_plan(steps=('Hide canvas item',))
    item_id = uuid4()
    assert send(projects, project_id, 'canvas.show', session=session, item=dict(
        id=item_id, projectId=project_id, kind='text', title='Source',
        position=dict(x=0, y=0), binding=dict(role='empty'),
    )).status == 'applied'
    store = tools.decisions
    turn = claim_execution(store, project_id, task_id, session)
    task = store.get_task(project_id, task_id)
    operation_id = step_operation_id(task, task['plan']['steps'][0])
    arguments = {'type': 'canvas.hide', 'payload': {'itemId': str(item_id)},
                 'expectedVersions': [{'objectType': 'canvas_item', 'id': str(item_id), 'revision': 2}]}
    first = await tools.execute(project_id, turn, session, f'cli:{operation_id}', 'execute_command', arguments, [], None, 'codex')
    assert first['status'] == 'rejected' and first['issues'][0]['code'] == 'revision_conflict'
    if finish_segment:
        failed = store.finalize_segment(project_id, turn, reply_text='Revision conflict', segment_status='complete')
        assert failed['stage'] == 'execution_failed' and failed['plan']['steps'][0]['status'] == 'failed'
    assert not store.get_task(project_id, task_id)['pendingWrites']
    edited = store.adjust_plan(project_id, session, task_id, PlanAdjustInput(planRevision=1))
    revised_step = edited['plan']['steps'][0]
    assert revised_step['status'] == 'pending' and step_operation_id(edited, revised_step) != operation_id
    retry_turn = claim_execution(store, project_id, task_id, session, revision=2)
    arguments['expectedVersions'][0]['revision'] = projects.snapshot(project_id).canvasItems[0].revision
    retry = await tools.execute(project_id, retry_turn, session, f'cli:{revised_step["operationId"]}',
                                'execute_command', arguments, [], None, 'codex')
    assert retry['status'] == 'applied'
    assert not projects.snapshot(project_id).canvasItems[0].visible


@pytest.mark.anyio
async def test_plan_revision_revokes_old_execution_and_preserves_pending_identity(tmp_path, draft_plan):
    projects, business, project_id, task_id, session = draft_plan()
    store = business.decisions
    turn_id = claim_execution(store, project_id, task_id, session)
    command = {'commandId': str(uuid4()), 'type': 'voice_create'}
    store.record_pending_write(project_id, turn_id, 'voice', command, 'original-input')
    with pytest.raises(ProjectError, match='不同输入'):
        store.record_pending_write(project_id, turn_id, 'voice', command, 'different-input')
    assert store.get_task(project_id, task_id)['pendingWrites'][0]['inputFingerprint'] == 'original-input'
    store.record_accepted_receipt(project_id, turn_id, 'voice', command, 'original-input', {'status': 'rejected'})

    gateway = ToolGateway(business, RunContext(
        runtime='default', project_id=project_id, turn_id=turn_id, session=session, directory=tmp_path,
        config=None, messages=[], selected_skills=[], mode='ask', task_id=task_id, task_stage='executing',
    ))
    await gateway.execution_lock.acquire()
    try:
        queued = asyncio.create_task(gateway.call('queued', 'execute_command', {
            'type': 'asset.writeText', 'payload': {'name': 'old.md', 'text': 'old'},
        }))
        await asyncio.sleep(0)
        revised = store.save_plan(project_id, turn_id, UpdatePlanInput(summary='Write B', steps=['Write B']))['task']
        assert revised['planRevision'] == 2 and revised['confirmedPlanRevision'] is None
    finally:
        gateway.execution_lock.release()
    rejected = await queued
    assert rejected.value['code'] == 'plan_confirmation_required'
    with pytest.raises(ProjectError) as stale:
        store.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=1))
    assert stale.value.code == 'plan_revision_stale'
    assert store.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=2))['state'] == 'claimed'
    assert store.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=2))['state'] == 'already_executing'
    assert not projects.snapshot(project_id).assets
    await gateway.close()


def test_disk_recovery_after_one_of_two_writes_commits(tmp_path, draft_plan):
    from opendirector.domain.creation.base import agent_command_id
    from opendirector.domain.creation.commands import command_fingerprint

    projects, tools, project_id, task_id, session = draft_plan(('Write A', 'Write B'))
    store = tools.decisions
    conversation_id = uuid5(project_id, 'assistant')
    turn_id = claim_execution(store, project_id, task_id, session)
    task = store.get_task(project_id, task_id)
    call_id = f"cli:{step_operation_id(task, task['plan']['steps'][0])}"
    command_id = agent_command_id(turn_id, call_id)
    command = parse_command({
        'type': 'asset.writeText', 'projectId': project_id, 'commandId': command_id,
        'payload': {'name': 'a.md', 'text': 'Deliverable A'},
    })
    store.record_pending_write(
        project_id, turn_id, call_id, command.model_dump(mode='json'), command_fingerprint(command), session=session,
    )
    store.begin_pending_write(project_id, turn_id, str(command_id), session)
    receipt = projects.execute(command, session=session, source='agent')
    assert receipt.status == 'applied'

    restarted = CreationProjects(LocalProjects(tmp_path))
    restored = DecisionStore(restarted).public_state(project_id, conversation_id)['tasks'][0]
    assert restored['stage'] == 'status_unknown'
    assert [step['status'] for step in restored['plan']['steps']] == ['completed', 'pending']
    assert restored['pendingWrites'] == []
    assert [record['commandId'] for record in restored['acceptedReceipts']] == [str(command_id)]
    assert restarted.receipt(project_id, command_id) == receipt
    assert [asset.name for asset in restarted.snapshot(project_id).assets] == ['a.md']


@pytest.mark.anyio
@pytest.mark.parametrize('runtime', ['codex', 'antigravity'])
@pytest.mark.parametrize('use_step_id', [False, True], ids=['unmapped-write', 'step-write'])
async def test_auto_plan_tracks_progress_without_confirmation(project, tmp_path, runtime, use_step_id):
    projects, pid, session = project
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    turn = uuid4()
    business.decisions.begin_task(pid, uuid5(pid, 'assistant'), turn,
        mode='auto', runtime=runtime, referenced_asset_ids=[])
    with projects.local.transaction() as db:
        directory, _, _ = projects._load(db, pid)
    gateway = ToolGateway(business, RunContext(runtime=runtime, project_id=pid, turn_id=turn,
        session=session, directory=directory, config=None, messages=[], selected_skills=[],
        mode='auto', task_id=turn, task_stage='running'))
    try:
        saved = await gateway.call('save-plan', 'update_plan', {'summary': 'Write and inspect', 'steps': [
            {'content': 'Write storyboard', 'kind': 'write'},
            {'content': 'Read project', 'kind': 'read'},
            {'content': 'Inspect result', 'kind': 'inspection'},
        ]})
        assert saved.error is None and saved.value['status'] == 'running'
        task = saved.value['task']
        assert task['stage'] == 'running' and task['confirmedPlanRevision'] is None
        assert await gateway._current_stage() == 'running'
        steps = task['plan']['steps']
        call_id = f'cli:{step_operation_id(task, steps[0])}' if use_step_id else f'cli:{uuid4()}'
        written = await gateway.call(call_id, 'execute_command', {
            'type': 'asset.writeText', 'payload': {'name': 'storyboard.md', 'text': 'A short scene'},
        })
        assert written.error is None and written.value['status'] == 'applied'
        extra = await gateway.call(f'cli:{uuid4()}', 'execute_command', {
            'type': 'asset.writeText', 'payload': {'name': 'notes.md', 'text': 'Additional notes'},
        })
        assert extra.error is None and extra.value['status'] == 'applied'
        observed = await gateway.call(f'cli:{step_operation_id(task, steps[1])}', 'read_project', {})
        assert observed.error is None
        # Auto inspection can name the step without supplying an operation ID.
        checked = await gateway.call(f'cli:{uuid4()}', 'complete_step', {
            'stepId': steps[2]['id'], 'summary': 'Inspected the storyboard',
        })
        assert checked.error is None
        persisted = business.decisions.get_task(pid, turn)
        assert persisted['stage'] == 'running'
        assert [step['status'] for step in persisted['plan']['steps']] == [
            'completed' if use_step_id else 'pending', 'completed', 'completed',
        ]
        assert len(persisted['acceptedReceipts']) == (3 if use_step_id else 2)
        assert {asset.name for asset in projects.snapshot(pid).assets} == {'storyboard.md', 'notes.md'}
        finished = business.decisions.finalize_segment(pid, turn, reply_text='Done', segment_status='completed')
        assert finished['stage'] == 'completed'
    finally:
        await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize(('name', 'action', 'allowed'), [
    ('motion_skills', None, True),
    ('motion_skill_read', None, True),
    ('motion_scene', None, True),
    ('motion_inspect', None, True),
    *[(name, action, action == 'get')
      for name in ('compression_task', 'structure_reference_task', 'blockout_task')
      for action in ('get', 'cancel', 'publish')],
    ('video_compress', None, False),
    ('video_structure_reference', None, False),
    ('video_blockout', None, False),
    ('motion_render', None, False),
    ('motion_edit', None, False),
])
async def test_planning_admits_motion_and_task_inspection_only(tmp_path, name, action, allowed):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    execute = AsyncMock(return_value={'status': 'observed'})
    business = SimpleNamespace(execute=execute)
    run = RunContext(runtime='codex', project_id=uuid4(), turn_id=uuid4(), session='test', directory=tmp_path,
        config=None, messages=[], selected_skills=[], mode='ask', task_stage='planning')
    arguments = ({'taskId': str(uuid4()), 'action': action} if action is not None
                 else {'editorId': str(uuid4())} if name in {'motion_inspect', 'motion_scene'}
                 else {'name': 'motion-director'} if name == 'motion_skill_read' else {})
    gateway = ToolGateway(business, run)
    try:
        result = await gateway.call('inspect-or-write', name, arguments)
        if allowed:
            assert result.error is None
            execute.assert_awaited_once()
        else:
            assert result.value['code'] == 'plan_confirmation_required'
            execute.assert_not_awaited()
    finally:
        await gateway.close()


@pytest.mark.anyio
@pytest.mark.requires_ffmpeg
async def test_planning_downloads_originals_but_gates_video_trim(tmp_path, project):
    import subprocess
    from dataclasses import replace
    from opendirector.agent.references import resolve_turn_references
    from test_creation_assets import import_asset, ref

    projects, pid, session = project
    source_file = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=64x48:r=24',
                    '-t', '1', '-c:v', 'mpeg4', '-threads', '1', str(source_file)], check=True, timeout=15)
    original = source_file.read_bytes()
    asset, _, _ = import_asset(project, source_file.name, original)
    node = uuid4()
    assert send(projects, pid, 'canvas.show', session=session, item=dict(
        id=node, projectId=pid, kind='video', binding=dict(role='material', objectRef=ref(asset)),
    )).status == 'applied'
    before = projects.snapshot(pid)
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    tid = uuid4()
    business.decisions.begin_task(pid, uuid5(pid, 'assistant'), tid,
        mode='ask', runtime='codex', referenced_asset_ids=[asset.id])
    run = RunContext(runtime='codex', project_id=pid, turn_id=tid, session=session, directory=tmp_path,
        config=None, messages=[], selected_skills=[], mode='ask', task_id=tid, task_stage='planning',
        turn_references=resolve_turn_references(before, tid,
            [{'type': 'reference', 'assetId': str(asset.id), 'nodeId': str(node)}], []))
    work = tmp_path / 'work'
    work.mkdir()
    gateway = ToolGateway(business, run)
    gateway.execution_directory = work
    download = {'assetId': str(asset.id), 'revision': asset.revision, 'path': 'inspection.mp4'}
    try:
        observed = await gateway.call('read-sources', 'read_project', {})
        assert observed.error is None
        assert observed.value['turnReferences'] == [run.turn_references[0].observation()]
        result = await gateway.call('inspect-source', 'asset_download', download)
        assert result.error is None
        assert (work / 'inspection.mp4').read_bytes() == original
        blocked = await gateway.call('trim-before-confirmation', 'execute_command', {
            'type': 'video.trim', 'payload': dict(sourceItemId=str(node), source=ref(asset).model_dump(mode='json'),
                startSeconds=0, endSeconds=0.5, name='Trimmed clip.mp4'),
        })
        assert blocked.error is not None and blocked.value['code'] == 'plan_confirmation_required'
        assert projects.snapshot(pid) == before
    finally:
        await gateway.close()

    task = business.decisions.save_plan(pid, tid, UpdatePlanInput(
        summary='Inspect the source', steps=[{'content': 'Download the source', 'kind': 'read'}],
    ))['task']
    turn = claim_execution(business.decisions, pid, tid, session)
    gateway = ToolGateway(business, replace(run, turn_id=turn, task_stage='executing'))
    gateway.execution_directory = work
    call_id = f"cli:{step_operation_id(task, task['plan']['steps'][0])}"
    try:
        invalid = await gateway.call(call_id, 'asset_download', {**download, 'revision': 0})
        assert invalid.error is not None and invalid.release_id
        completed = await gateway.call(call_id, 'asset_download', {**download, 'path': 'confirmed.mp4'})
        assert completed.error is None
        assert (work / 'confirmed.mp4').read_bytes() == original
        assert business.decisions.get_task(pid, tid)['plan']['steps'][0]['status'] == 'completed'
        assert projects.snapshot(pid) == before
    finally:
        await gateway.close()


@pytest.mark.anyio
async def test_gateway_rechecks_stage_for_queued_writes_and_planning_boundary(tmp_path, project, monkeypatch):
    projects, pid, session = project
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    tid, cid = uuid4(), uuid5(pid, 'assistant')
    business.decisions.begin_task(
        pid, cid, tid, mode='ask', runtime='default', referenced_asset_ids=[]
    )
    run = RunContext(
        runtime='default',
        project_id=pid,
        turn_id=tid,
        session=session,
        directory=tmp_path,
        config=None,
        messages=[],
        selected_skills=[],
        mode='ask',
        task_id=tid,
        task_stage='planning',
    )
    gateway = ToolGateway(business, run)

    blocked_write = await gateway.call(
        'write-during-plan',
        'execute_command',
        {'type': 'asset.writeText', 'payload': {'name': 'blocked.md', 'text': 'should not write'}},
    )
    assert blocked_write.error is not None
    assert blocked_write.value.get('code') == 'plan_confirmation_required'
    assert len(projects.snapshot(pid).assets) == 0

    entered_ask = asyncio.Event()
    release_ask = asyncio.Event()
    execute = business.execute

    async def hold_question(project_id, turn_id, session_id, call_id, name, arguments, *rest):
        if name == 'ask_user':
            entered_ask.set()
            await release_ask.wait()
        return await execute(project_id, turn_id, session_id, call_id, name, arguments, *rest)

    monkeypatch.setattr(business, 'execute', hold_question)
    ask_task = asyncio.create_task(gateway.call('call-ask', 'ask_user', {'questions': SAMPLE_QUESTIONS}))
    await entered_ask.wait()
    queued_read = asyncio.create_task(gateway.call('call-after-ask', 'read_project', {}))
    queued_write = asyncio.create_task(
        gateway.call(
            'write-after-ask',
            'execute_command',
            {'type': 'asset.writeText', 'payload': {'name': 'late.md', 'text': 'blocked'}},
        )
    )
    await asyncio.sleep(0.01)
    release_ask.set()
    ask_res, read_res, write_res = await asyncio.gather(ask_task, queued_read, queued_write)
    assert ask_res.error is None
    assert ask_res.value['status'] == 'waiting_input'
    assert read_res.error is not None and read_res.value.get('code') == 'task_waiting_input'
    assert write_res.error is not None and write_res.value.get('code') == 'task_waiting_input'
    assert gateway.attempted_after_waiting.is_set()
    assert len(projects.snapshot(pid).assets) == 0
    await gateway.close()


@pytest.mark.anyio
async def test_missing_artifact_file_is_retryable_with_same_operation_id_and_allows_adjustment(tmp_path, draft_plan):
    projects, business, project_id, task_id, session = draft_plan(steps=('Publish rendered artifact',))
    store = business.decisions
    turn_id = claim_execution(store, project_id, task_id, session)
    work = tmp_path / 'exec-work'
    work.mkdir()

    @asynccontextmanager
    async def publish_gateway(turn):
        task = store.get_task(project_id, task_id)
        gateway = ToolGateway(business, RunContext(
            runtime='codex', project_id=project_id, turn_id=turn, session=session, directory=tmp_path,
            config=None, messages=[], selected_skills=[], mode='ask', task_id=task_id, task_stage='executing',
        ))
        gateway.execution_directory = work
        try:
            yield gateway, f"cli:{step_operation_id(task, task['plan']['steps'][0])}"
        finally:
            await gateway.close()

    publish_args = {
        'type': 'artifact.publish',
        'payload': {'name': 'deliverable.txt', 'path': 'deliverable.txt', 'expectedKind': 'text', 'sources': []},
    }
    async with publish_gateway(turn_id) as (gateway, call_id):
        # Missing input fails before dispatch; the operation remains retryable.
        missing = await gateway.call(call_id, 'execute_command', publish_args)
        assert missing.error is not None and missing.retryable is True
        after_missing = store.get_task(project_id, task_id)
        assert after_missing['pendingWrites'] == []

        # Conflicting input with the same call_id is still rejected.
        conflict = await gateway.call(call_id, 'execute_command', {
            'type': 'artifact.publish',
            'payload': {'name': 'other.txt', 'path': 'other.txt', 'expectedKind': 'text', 'sources': []},
        })
        assert '不同输入' in (conflict.error or '')

        # Reconciling after a simulated restart does not block adjust_plan.
        restarted_store = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
        reconciled = restarted_store.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
        assert reconciled['stage'] == 'execution_failed' and reconciled['pendingWrites'] == []
        assert not projects.snapshot(project_id).assets

    # Retry the adjusted step within one turn, using the same operation ID.
    adjusted = store.adjust_plan(project_id, session, task_id, PlanAdjustInput(planRevision=1))
    assert adjusted['planRevision'] == 2 and adjusted['stage'] == 'waiting_confirmation'
    turn_v2 = claim_execution(store, project_id, task_id, session, revision=2)
    async with publish_gateway(turn_v2) as (gateway, call_id):
        fail_first = await gateway.call(call_id, 'execute_command', publish_args)
        assert fail_first.error is not None and fail_first.retryable is True
        (work / 'deliverable.txt').write_text('Final script content', encoding='utf-8')
        retried = await gateway.call(call_id, 'execute_command', publish_args)
        assert retried.error is None and retried.value['status'] == 'applied'
        done = store.finalize_segment(project_id, turn_v2, reply_text='Published.', segment_status='complete')
        assert done['stage'] == 'completed'
        assert [a.name for a in projects.snapshot(project_id).assets] == ['deliverable.txt']


def test_plan_with_read_and_inspection_steps_reaches_completed_and_voice_step_replays(tmp_path, draft_plan, monkeypatch):
    from typer.testing import CliRunner
    from opendirector import cli
    from opendirector.application.voice_library import VoiceLibrary

    projects, business, project_id, task_id, session = draft_plan(
        steps=(
            {'content': 'Read current project state', 'kind': 'read'},
            {'content': 'Inspect local storyboard notes', 'kind': 'inspection'},
            'Upload custom voice',
        ),
    )
    voice_model = ModelConfigs(tmp_path).save(
        'audio', 'http://voice.test/v1', 'Drama3', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none',
    )['id']
    voice_calls = []

    def fake_voice_create(self, model_id, data, **kwargs):
        kwargs['before_submit']()
        voice_calls.append((model_id, data, kwargs['name']))
        return {'voiceId': 'voice-step-3', 'connectionId': kwargs['connection_id']}

    monkeypatch.setattr(VoiceLibrary, 'create', fake_voice_create)
    monkeypatch.setattr(VoiceLibrary, '_config', lambda self, mid: ({'id': mid}, {'maxBytes': 1024 * 1024}))

    store = business.decisions
    turn_id = claim_execution(store, project_id, task_id, session)
    task = store.get_task(project_id, task_id)
    read_op, inspect_op, voice_op = (str(step_operation_id(task, step)) for step in task['plan']['steps'])

    work = tmp_path / 'voice-work'
    work.mkdir(parents=True)
    sample = work / 'sample.wav'
    sample.write_bytes(b'RIFFfakewav')

    monkeypatch.setenv('OPENDIRECTOR_AGENT_SOCKET', 'in-process-bridge')

    def bridge_call(self, name, arguments, *, identity=None):
        call_key = f'cli:{identity or uuid4()}'
        return asyncio.run(business.execute(
            project_id, turn_id, session, call_key, name, arguments,
            roots=[], config=None, native_runtime='codex', execution_directory=work,
        ))

    def run_cli(*args):
        runner = CliRunner()
        res = runner.invoke(cli.app, ['--project', str(project_id), *args])
        assert res.exit_code == 0, (res.output, res.exception)
        return json.loads(res.output)

    monkeypatch.setattr(cli.Client, 'call', bridge_call)
    run_cli('--operation-id', read_op, 'project', 'show')
    run_cli('--operation-id', inspect_op, 'plan', 'complete-step', '--step', 'step-2', '--summary', 'Verified notes.')
    voice_args = ('--operation-id', voice_op, 'voice', 'create', str(sample),
                  '--model', voice_model, '--connection', 'conn-1', '--name', 'Narrator')
    created_voice = run_cli(*voice_args)
    assert run_cli(*voice_args) == created_voice == {'voiceId': 'voice-step-3', 'connectionId': 'conn-1'}
    assert len(voice_calls) == 1

    final = store.finalize_segment(project_id, turn_id, reply_text='All steps done.', segment_status='complete')
    assert final['stage'] == 'completed'
    assert [s['status'] for s in final['plan']['steps']] == ['completed', 'completed', 'completed']


@pytest.mark.anyio
async def test_only_business_receipt_can_complete_write_step(draft_plan):
    projects, business, project_id, task_id, session = draft_plan()
    turn = claim_execution(business.decisions, project_id, task_id, session)
    task = business.decisions.get_task(project_id, task_id)
    call = f"cli:{task['plan']['steps'][0]['operationId']}"
    args = (project_id, turn, session, call)
    with pytest.raises(ProjectError, match='只有检查步骤'):
        await business.execute(*args, 'complete_step', {'stepId': 'step-1', 'summary': 'Done'}, [], None)
    await business.execute(*args, 'read_project', {}, [], None)
    task = business.decisions.finalize_segment(project_id, turn, reply_text='Done', segment_status='complete')
    assert task['stage'] == 'status_unknown' and task['plan']['steps'][0]['status'] == 'pending'
    assert not task['acceptedReceipts'] and not projects.snapshot(project_id).assets


@pytest.mark.anyio
@pytest.mark.parametrize('tool_name', ['voice_create', 'voice_delete'])
async def test_voice_dispatch_starts_after_preflight(draft_plan, tmp_path, tool_name):
    import httpx
    from test_voice_library import config, library, wav

    _, business, project_id, task_id, session = draft_plan(('Update provider voices',))
    voice_config = {**config('Drama3'), 'id': str(uuid4())}
    calls = []

    def provider(request):
        calls.append(request.method)
        if request.method == 'GET':
            return httpx.Response(200, json={
                'voices': ['alice'], 'uploaded_voices': [{'id': 'alice', 'embedding_source': 'audio'}],
            })
        raise httpx.ReadTimeout('Provider result did not arrive', request=request)

    business.voices = library(voice_config, provider)
    _, caps = business.voices._config(voice_config['id'])
    work = tmp_path / 'run'
    work.mkdir()
    recording = work / 'sample.wav'
    recording.write_bytes(wav())
    store = business.decisions
    turn = claim_execution(store, project_id, task_id, session)

    async def send_voice(turn, step, connection):
        arguments = {'modelConfigId': voice_config['id'], 'connectionId': connection}
        if tool_name == 'voice_create':
            arguments.update(name='Narrator', path=str(recording), consent='fixture', refText='Hello')
        else:
            arguments['voiceId'] = 'alice'
        return await business.execute(
            project_id, turn, session, f"cli:{step['operationId']}", tool_name, arguments, [],
            None, execution_directory=work,
        )

    first = store.get_task(project_id, task_id)['plan']['steps'][0]
    with pytest.raises(ProjectError) as error:
        await send_voice(turn, first, 'stale')
    assert error.value.code == 'voice_connection_changed' and not calls
    failed = store.finalize_segment(project_id, turn, reply_text='', segment_status='complete')
    assert failed['stage'] == 'execution_failed' and not failed['pendingWrites']
    adjusted = store.adjust_plan(project_id, session, task_id, PlanAdjustInput(planRevision=1))
    turn = claim_execution(store, project_id, task_id, session, revision=2)
    step = adjusted['plan']['steps'][0]
    with pytest.raises(ProjectError) as error:
        await send_voice(turn, step, caps['connectionId'])
    assert error.value.code == 'voice_provider_timeout'
    writes = [method for method in calls if method != 'GET']
    assert writes == ['POST' if tool_name == 'voice_create' else 'DELETE']
    restored = store.public_state(project_id, adjusted['conversationId'])['tasks'][0]
    assert restored['stage'] == 'status_unknown' and restored['pendingWrites'][0]['dispatchState'] == 'dispatched'


@pytest.mark.anyio
async def test_plan_step_operation_id_recovers_after_schema_validation_error_in_same_turn(draft_plan):
    projects, business, project_id, task_id, session = draft_plan(steps=('Create cover generation node',))
    store = business.decisions
    turn_id = claim_execution(store, project_id, task_id, session)
    task = store.get_task(project_id, task_id)
    call_id = f"cli:{step_operation_id(task, task['plan']['steps'][0])}"
    gateway = ToolGateway(business, RunContext(
        runtime='default', project_id=project_id, turn_id=turn_id, session=session,
        directory=projects.local.root, config=None, messages=[], selected_skills=[],
        mode='ask', task_id=task_id, task_stage='executing',
    ))
    try:
        # First attempt omits payload fields -> schema validation error before record_pending_write.
        bad = await gateway.call(call_id, 'execute_command', {'type': 'canvas.createGeneration', 'payload': {}})
        assert bad.error is not None and bad.release_id is True

        # Second attempt with corrected payload and the same mandatory stepOperationId completes the step.
        spec_id, item_id = str(uuid4()), str(uuid4())
        good = await gateway.call(call_id, 'execute_command', {
            'type': 'canvas.createGeneration',
            'payload': {
                'spec': {'id': spec_id, 'projectId': str(project_id), 'kind': 'image', 'purpose': 'generation'},
                'item': {
                    'id': item_id, 'projectId': str(project_id), 'kind': 'image',
                    'position': {'x': 200, 'y': 200},
                    'binding': {'role': 'generation', 'objectRef': {'id': spec_id}},
                },
            },
        })
        assert good.error is None and good.value['status'] == 'applied'
        final = store.finalize_segment(project_id, turn_id, reply_text='Cover node created.', segment_status='complete')
        assert final['stage'] == 'completed'
        assert [s['status'] for s in final['plan']['steps']] == ['completed']
    finally:
        await gateway.close()


@pytest.mark.parametrize('runtime', ['default', 'opencode', 'claude', 'codex', 'deepseek', 'pi', 'jiuwenswarm', 'antigravity'])
def test_runtime_ask_capability_is_explicit_and_shared(runtime):
    from opendirector.agent.runtime import RuntimeSpec, runtime_spec
    from opendirector.domain.agent_runtime import supports_ask

    assert runtime_spec(runtime).supportsAsk is supports_ask(runtime)
    assert supports_ask(runtime) is (runtime not in {'jiuwenswarm', 'antigravity'})
    assert not supports_ask('unverified-runtime')
    assert not RuntimeSpec(id='unverified-runtime', label='Future', group='harness',
                           modelSource='cli', modelOverride=True, engine='unverified-runtime').supportsAsk


@pytest.mark.anyio
async def test_public_state_keeps_live_execution_claim_and_reconciles_only_after_exit(draft_plan):
    _, tools, pid, task_id, session = draft_plan()
    store = tools.decisions
    turn = claim_execution(store, pid, task_id, session, dispatch=False)
    live = store.public_state(pid, uuid5(pid, 'assistant'), active_turn_id=turn)['tasks'][0]
    assert live['stage'] == 'executing' and live['pendingModelTurnId'] == str(turn)
    recovered = store.public_state(pid, uuid5(pid, 'assistant'))['tasks'][0]
    assert recovered['stage'] == 'waiting_confirmation' and recovered['confirmedPlanRevision'] is None
    assert claim_execution(store, pid, task_id, session) == turn


# Real CLI pipes and the real tool gateway, with only the external harness replaced.
RUNTIME_FIXTURE = r'''
import json, os, subprocess, sys, time
from pathlib import Path
engine, phase, ending = (os.environ[key] for key in ('S2_ENGINE', 'S2_PHASE', 'S2_ENDING'))
sid = 'plan-session'
def emit(record):
 print(json.dumps(record), flush=True)
def response(request, value):
 emit(dict(jsonrpc='2.0', id=request['id'], result=value))
def call(*arguments, body=None):
 result = subprocess.run([sys.executable, '-m', 'opendirector.cli', *arguments],
  input=json.dumps(body) if body is not None else None, text=True, capture_output=True, timeout=15)
 assert result.returncode == 0, result.stderr + result.stdout
 return json.loads(result.stdout)
def run_tools(prompt):
 assert Path(os.environ['S2_DISPATCH_MARKER']).is_file(), 'prompt dispatched before checkpoint'
 assert '3 to 5 distinct suggestions' not in prompt
 if phase == 'ask':
  assert 'Mandatory Interactive Clarification' in prompt
  result = call('ask-user', '--file', '-', body={'questions':[{'id':'duration','question':'Duration?',
   'options':[{'id':'8s','label':'8 seconds','impact':'Compact story'}]}]})
  assert result['status'] == 'waiting_input'
 else:
  assert 'Mandatory Interactive Clarification' not in prompt
  if phase == 'plan':
   assert '12 seconds' in prompt
   result = call('plan', 'save', '--summary', '12 seconds', '--step', 'Save storyboard')
   assert result['status'] == 'waiting_confirmation'
  else:
   result = call('--operation-id', os.environ['S2_OPERATION'], 'asset', 'write-text',
    '--name', 'storyboard.md', '--text', '12 seconds')
   assert result['status'] == 'applied'
 if ending == 'attempt_after_waiting':
  rejected = subprocess.run([sys.executable, '-m', 'opendirector.cli', 'project', 'show'], capture_output=True)
  assert rejected.returncode != 0
 if ending == 'linger':
  time.sleep(40)
if engine == 'deepseek':
 for line in sys.stdin:
  request = json.loads(line)
  method = request['method']
  if method == 'initialize':
   response(request, {'protocolVersion':1})
  elif method in {'session/new', 'session/resume'}:
   assert (method == 'session/resume') == (phase != 'ask')
   response(request, {'sessionId':sid, 'configOptions':[]})
  elif method == 'session/set_config_option':
   if ending == 'reject_config':
    emit(dict(jsonrpc='2.0', id=request['id'], error={'code':-1,'message':'Rejected config'}))
   else:
    response(request, {'configOptions':[]})
  elif method == 'session/prompt':
   run_tools('\n'.join(block['text'] for block in request['params']['prompt']))
   emit(dict(jsonrpc='2.0', method='session/update',params=dict(sessionId=sid,
    update=dict(sessionUpdate='agent_message_chunk',content=dict(type='text',text='Saved.')))))
   if ending in {'missing_completion', 'attempt_after_waiting'}:
    if ending == 'attempt_after_waiting': time.sleep(40)
    break
   response(request, {'stopReason':'end_turn'})
  elif method == 'session/close':
   response(request, {})
   break
else:
 prompt = sys.stdin.read()
 if phase != 'ask': assert sid in sys.argv, sys.argv
 run_tools(prompt)
 if engine == 'codex':
  emit({'type':'thread.started','thread_id':sid})
  emit({'type':'item.completed','item':{'type':'agent_message','text':'Saved.'}})
  completion = {'type':'turn.completed'}
 elif engine == 'claude':
  emit({'type':'assistant','session_id':sid,'message':{'content':[{'type':'text','text':'Saved.'}]}})
  completion = {'type':'result','is_error':False}
 elif engine == 'pi':
  emit({'type':'session','id':sid})
  completion = {'type':'agent_end','messages':[{'role':'assistant','stopReason':'stop','content':[]}]}
 else:
  emit({'type':'text','sessionID':sid,'part':{'text':'Saved.'}})
  completion = {'type':'step_finish','part':{'reason':'stop'}}
 if ending == 'attempt_after_waiting': time.sleep(40)
 if ending != 'missing_completion': emit(completion)
'''


@pytest.fixture
def protocol_runtime(project, tmp_path, monkeypatch):
    import sys
    from opendirector.agent import cli_transport, deepseek, native

    script = tmp_path / 'plan_harness.py'
    script.write_text(RUNTIME_FIXTURE, encoding='utf-8')
    marker = tmp_path / 'dispatched'
    monkeypatch.setenv('S2_DISPATCH_MARKER', str(marker))
    monkeypatch.setenv('S2_ENDING', 'complete')
    monkeypatch.setattr(native, 'codex_session_available', lambda _: True)

    def command(runtime, work, socket, token, model, model_url, catalog, **kwargs):
        return [sys.executable, str(script)], cli_transport.environment(work, socket, kwargs.get('bridge_env'))

    monkeypatch.setattr(native, 'command', command)
    monkeypatch.setattr(deepseek, 'command', lambda *args: ([sys.executable, str(script)], {}, None))
    projects, pid, session = project
    tools = AgentTools(projects, None, ModelConfigs(tmp_path))
    directory = projects.root / 'Unified'
    default_config = {'id': str(uuid4()), 'modelId': 'test', 'apiKey': '', 'url': 'http://localhost:1',
                      'protocol': 'openai', 'connectionType': 'self_hosted'}

    def context(runtime, turn, *, stage='planning', messages=None, on_dispatched=None):
        async def dispatched():
            marker.touch()
            if on_dispatched is not None:
                await on_dispatched()
        return RunContext(runtime=runtime, project_id=pid, turn_id=turn, session=session,
            directory=directory, config=default_config if runtime == 'default' else None,
            messages=messages or [{'role':'user','content':'Plan a video'}],
            selected_skills=[], conversation_id=uuid5(pid, 'assistant'), mode='ask',
            task_stage=stage, on_dispatched=dispatched)

    async def collect(run):
        gateway = ToolGateway(tools, run)
        async with asyncio.timeout(25):
            events = [event async for event in native.NativeRuntime().stream(run, gateway)]
        return gateway, events

    return tools, context, collect, marker


@pytest.mark.anyio
@pytest.mark.parametrize('runtime', ['default', 'opencode', 'claude', 'codex', 'pi', 'deepseek'])
async def test_native_ask_plan_execution_resumes_completed_sessions(protocol_runtime, project, monkeypatch, runtime):
    from opendirector.agent.decisions import build_continuation_prompt_block, build_execution_prompt_block

    tools, context, collect, marker = protocol_runtime
    projects, pid, session = project
    store = tools.decisions
    turn = uuid4()
    task = store.begin_task(pid, uuid5(pid, 'assistant'), turn, mode='ask', runtime=runtime, referenced_asset_ids=[])
    monkeypatch.setenv('S2_ENGINE', runtime)
    monkeypatch.setenv('S2_PHASE', 'ask')
    run = context(runtime, turn)
    gateway, events = await collect(run)
    assert gateway.waiting_event.is_set() and marker.is_file()
    decision = next(event['decision'] for event in events if event['type'] == 'decision')
    assert json.loads((run.native_session_path() / 'session.json').read_text())['sessionId'] == 'plan-session'
    assert not projects.snapshot(pid).assets
    answer = store.submit_answer(pid, session, decision['requestId'], DecisionAnswerSubmit.model_validate({
        'answers':[{'questionId':'duration','source':'custom','customText':'12 seconds'}],
    }))
    continued = store.claim_continuation(pid, session, answer['continuationId'])
    continuation_id = UUID(answer['continuationId'])

    def checkpoint(segment):
        called = False
        async def dispatched():
            nonlocal called
            if not called:
                store.mark_model_dispatched(pid, turn, segment)
                called = True
        return dispatched

    messages = [*run.messages, {'role':'assistant','content':'Choose duration'},
                {'role':'user','content':build_continuation_prompt_block(continued['task'], continued['decision'])}]
    marker.unlink()
    monkeypatch.setenv('S2_PHASE', 'plan')
    planning = context(runtime, continuation_id, stage='resuming', messages=messages,
                       on_dispatched=checkpoint(continuation_id))
    _, events = await collect(planning)
    saved = next(event['task'] for event in events if event['type'] == 'task')
    assert saved['plan']['summary'] == '12 seconds'
    store.finalize_segment(pid, continuation_id, reply_text='Saved.', segment_status='complete')
    confirmed = store.claim_plan_execution(pid, session, turn, PlanConfirmInput(planRevision=saved['planRevision']))
    execution_id = UUID(confirmed['continuationId'])
    monkeypatch.setenv('S2_OPERATION', confirmed['task']['plan']['steps'][0]['operationId'])
    monkeypatch.setenv('S2_PHASE', 'execute')
    messages += [{'role':'assistant','content':'Saved.'},
                 {'role':'user','content':build_execution_prompt_block(confirmed['task'])}]
    executing = context(runtime, execution_id, stage='executing', messages=messages,
                        on_dispatched=checkpoint(execution_id))
    await collect(executing)
    done = store.finalize_segment(pid, execution_id, reply_text='Saved.', segment_status='complete')
    assert done['stage'] == 'completed' and len(done['acceptedReceipts']) == 1
    assert [asset.name for asset in projects.snapshot(pid).assets] == ['storyboard.md']


@pytest.mark.anyio
@pytest.mark.parametrize('runtime', ['default', 'opencode', 'claude', 'codex', 'pi', 'deepseek'])
async def test_native_session_requires_completion_event(protocol_runtime, project, monkeypatch, runtime):
    tools, context, collect, _ = protocol_runtime
    _, pid, _ = project
    turn = uuid4()
    tools.decisions.begin_task(pid, uuid5(pid, 'assistant'), turn, mode='ask', runtime=runtime, referenced_asset_ids=[])
    monkeypatch.setenv('S2_ENGINE', runtime)
    monkeypatch.setenv('S2_PHASE', 'ask')
    monkeypatch.setenv('S2_ENDING', 'missing_completion')
    run = context(runtime, turn)
    if runtime == 'deepseek':
        with pytest.raises(ProjectError, match='回复完成前退出'):
            await collect(run)
    else:
        _, events = await collect(run)
        assert any(event['type'] == 'decision' for event in events)
    assert not (run.native_session_path() / 'session.json').exists()


@pytest.mark.anyio
@pytest.mark.parametrize('runtime', ['codex', 'deepseek'])
@pytest.mark.parametrize('ending', ['linger', 'attempt_after_waiting'])
async def test_native_stops_after_waiting_and_preserves_decision(protocol_runtime, project, monkeypatch, runtime, ending):
    tools, context, collect, _ = protocol_runtime
    projects, pid, _ = project
    turn = uuid4()
    tools.decisions.begin_task(pid, uuid5(pid, 'assistant'), turn, mode='ask', runtime=runtime, referenced_asset_ids=[])
    monkeypatch.setenv('S2_ENGINE', runtime)
    monkeypatch.setenv('S2_PHASE', 'ask')
    monkeypatch.setenv('S2_ENDING', ending)
    run = context(runtime, turn)
    gateway, events = await collect(run)
    assert gateway.waiting_event.is_set()
    assert gateway.attempted_after_waiting.is_set() is (ending == 'attempt_after_waiting')
    assert any(event['type'] == 'decision' for event in events)
    assert tools.decisions.task_for_turn(pid, turn)['stage'] == 'waiting_input'
    assert not projects.snapshot(pid).assets
    assert not (run.native_session_path() / 'session.json').exists()


@pytest.mark.anyio
async def test_deepseek_config_failure_does_not_mark_model_dispatched(protocol_runtime, project, monkeypatch):
    _, context, collect, marker = protocol_runtime
    monkeypatch.setenv('S2_ENGINE', 'deepseek')
    monkeypatch.setenv('S2_PHASE', 'ask')
    monkeypatch.setenv('S2_ENDING', 'reject_config')
    run = context('deepseek', uuid4())
    run.runtime_model = 'test-model'
    with pytest.raises(ProjectError, match='session/set_config_option'):
        await collect(run)
    assert not marker.exists()


@pytest.mark.anyio
async def test_native_retry_uses_new_workspace_after_pre_dispatch_failure(protocol_runtime, project, monkeypatch):
    tools, context, collect, marker = protocol_runtime
    _, pid, _ = project
    turn = uuid4()
    tools.decisions.begin_task(pid, uuid5(pid, 'assistant'), turn, mode='ask', runtime='codex', referenced_asset_ids=[])
    monkeypatch.setenv('S2_ENGINE', 'codex')
    monkeypatch.setenv('S2_PHASE', 'ask')
    original = context('codex', turn)
    async def reject():
        raise ProjectError('Plan changed before dispatch', 409, code='plan_revision_stale')
    original.on_dispatched = reject
    with pytest.raises(ProjectError, match='Plan changed'):
        await collect(original)
    assert not marker.exists()
    first_work = original.directory / 'agent-runs' / str(turn) / 'work'
    sentinel = first_work / 'keep.txt'
    sentinel.write_text('original')
    gateway, _ = await collect(context('codex', turn))
    assert gateway.execution_directory != first_work
    assert sentinel.read_text() == 'original'


@pytest.mark.anyio
async def test_pre_write_validation_failure_retries_only_original_input(draft_plan, monkeypatch):
    from pydantic import TypeAdapter

    projects, tools, pid, task_id, session = draft_plan()
    turn = claim_execution(tools.decisions, pid, task_id, session)
    task = tools.decisions.get_task(pid, task_id)
    call = f"cli:{task['plan']['steps'][0]['operationId']}"
    gateway = ToolGateway(tools, RunContext(runtime='codex', project_id=pid, turn_id=turn, session=session,
        directory=projects.root / 'Unified', config=None, messages=[], selected_skills=[],
        mode='ask', task_stage='executing'))
    arguments = {'type': 'generationSpec.create', 'payload': {'spec': {
        'id': str(uuid4()), 'projectId': str(pid), 'kind': 'image', 'purpose': 'generation',
    }}}
    try:
        with monkeypatch.context() as failure:
            def reject_before_write(*args, **kwargs):
                TypeAdapter(int).validate_python('unavailable preflight input', strict=True)
            failure.setattr(projects, 'execute', reject_before_write)
            result = await gateway.call(call, 'execute_command', arguments)
        assert result.error and result.retryable and not result.release_id
        assert not projects.snapshot(pid).generationSpecs
        conflict = await gateway.call(call, 'execute_command', {
            **arguments, 'payload': {'spec': {**arguments['payload']['spec'], 'prompt': 'changed'}},
        })
        assert conflict.error and conflict.value['code'] == 'command_conflict'
        accepted = await gateway.call(call, 'execute_command', arguments)
        assert accepted.error is None and accepted.value['status'] == 'applied'
        assert len(projects.snapshot(pid).generationSpecs) == 1
    finally:
        await gateway.close()

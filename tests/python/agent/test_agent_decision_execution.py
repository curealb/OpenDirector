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
        revised = store.adjust_plan(project_id, session, task_id, PlanAdjustInput(
            planRevision=1, steps=[{'content': 'Review duration', 'kind': 'read'}],
        ))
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
    with pytest.raises(ProjectError) as refused:
        store.save_plan(project_id, turn_id, UpdatePlanInput(summary='Duration: 12 seconds', steps=['Write storyboard']))
    assert refused.value.code == 'plan_step_reexecution_required'
    revised = store.adjust_plan(project_id, session, task_id, PlanAdjustInput(
        planRevision=1, prompt='Duration: 12 seconds', steps=['Write storyboard'], retainStepIds=[],
    ))
    revised_step = revised['plan']['steps'][0]
    assert revised_step['status'] == 'pending'
    assert step_operation_id(revised, revised_step) != original_id
    revised_turn = claim_execution(store, project_id, task_id, session, 2)
    second = await tools.execute(project_id, revised_turn, session, f'cli:{step_operation_id(revised, revised_step)}', 'execute_command', {
        'type': 'asset.writeText', 'payload': {'name': '12-second.md', 'text': '12 seconds'},
    }, [], None, 'codex')
    assert second['status'] == 'applied'
    assert sorted(asset.name for asset in projects.snapshot(project_id).assets) == ['12-second.md', '8-second.md']


@pytest.mark.anyio
async def test_reordered_plan_replays_retained_write_after_reopening(tmp_path, draft_plan, monkeypatch):
    projects, tools, project_id, task_id, session = draft_plan(('Write A', 'Write B'))
    store = tools.decisions
    first_turn = claim_execution(store, project_id, task_id, session)
    initial = store.get_task(project_id, task_id)
    call_id = f"cli:{step_operation_id(initial, initial['plan']['steps'][0])}"
    args = {'type': 'asset.writeText', 'payload': {'name': 'a.md', 'text': 'Deliverable A'}}
    first = await tools.execute(project_id, first_turn, session, call_id, 'execute_command', args, [], None, 'codex')
    assert first['status'] == 'applied'

    reordered = ['Write B', 'Write A', 'Write C']
    with pytest.raises(ProjectError) as refusal:
        store.save_plan(project_id, first_turn, UpdatePlanInput(summary='Duration: 8 seconds', steps=reordered))
    assert refusal.value.code == 'plan_step_reexecution_required'
    store.finalize_segment(project_id, first_turn, reply_text='A saved', segment_status='complete')
    revision = store.adjust_plan(project_id, session, task_id, PlanAdjustInput(
        planRevision=1, steps=reordered, retainStepIds=['step-1'],
    ))
    assert revision['plan']['steps'][1]['status'] == 'completed'

    reopened = CreationProjects(LocalProjects(projects.local.repository))
    tools = AgentTools(reopened, None, ModelConfigs(tmp_path))
    store = tools.decisions
    assert store.get_task(project_id, task_id) == revision
    new_operation = step_operation_id(revision, revision['plan']['steps'][2])
    new_args = {'type': 'asset.writeText', 'payload': {'name': 'c.md', 'text': 'Deliverable C'}}
    with pytest.raises(ProjectError) as not_approved:
        await tools.execute(project_id, first_turn, session, f'cli:{new_operation}', 'execute_command', new_args, [], None, 'codex')
    assert not_approved.value.code == 'plan_confirmation_required'
    with pytest.raises(ProjectError) as stale:
        store.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=1))
    assert stale.value.code == 'plan_revision_stale'
    turn = claim_execution(store, project_id, task_id, session, revision=2)
    assert store.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=2))['state'] == 'already_executing'

    dispatched = []
    execute = tools.assets.execute

    def record_dispatch(command, **kwargs):
        dispatched.append(str(command.commandId))
        return execute(command, **kwargs)

    monkeypatch.setattr(tools.assets, 'execute', record_dispatch)
    assert await tools.execute(project_id, turn, session, call_id, 'execute_command', args, [], None, 'codex') == first
    fresh = await tools.execute(project_id, turn, session, f'cli:{new_operation}', 'execute_command', new_args, [], None, 'codex')
    assert fresh['status'] == 'applied' and dispatched == [fresh['commandId']]
    assert len(store.get_task(project_id, task_id)['acceptedReceipts']) == 2
    assert sorted(asset.name for asset in reopened.snapshot(project_id).assets) == ['a.md', 'c.md']


@pytest.mark.anyio
@pytest.mark.parametrize('pending_call', [None, 'attached', 'detached'], ids=['settled', 'attached', 'detached'])
async def test_pause_after_removing_a_completed_write(tmp_path, draft_plan, pending_call):
    projects, tools, project_id, task_id, session = draft_plan(('Write A', 'Write B'))
    store = tools.decisions
    first_turn = claim_execution(store, project_id, task_id, session)
    initial = store.get_task(project_id, task_id)
    first_operation = step_operation_id(initial, initial['plan']['steps'][0])
    receipt = await tools.execute(project_id, first_turn, session, f'cli:{first_operation}', 'execute_command', {
        'type': 'asset.writeText', 'payload': {'name': 'a.md', 'text': 'Deliverable A'},
    }, [], None, 'codex')
    assert receipt['status'] == 'applied'

    store.adjust_plan(project_id, session, task_id, PlanAdjustInput(
        planRevision=1, steps=['Write B'], retainStepIds=[],
    ))
    execution = claim_execution(store, project_id, task_id, session, revision=2)
    before = store.get_task(project_id, task_id)
    draft = {'summary': 'Revised deliverables', 'steps': ['Write B after clarification']}
    if pending_call is not None:
        operation_id = step_operation_id(before, before['plan']['steps'][0]) if pending_call == 'attached' else uuid4()
        call_id = f'cli:{operation_id}'
        command = parse_command({
            'type': 'asset.writeText', 'projectId': project_id, 'commandId': store.command_id_for_write(project_id, execution, call_id),
            'payload': {'name': 'b.md', 'text': 'Deliverable B'},
        })
        store.record_pending_write(project_id, execution, call_id, command.model_dump(mode='json'), 'write-b', session=session)
        store.begin_pending_write(project_id, execution, str(command.commandId), session)
        before = store.get_task(project_id, task_id)

    gateway = ToolGateway(tools, RunContext(
        runtime='codex', project_id=project_id, turn_id=execution, session=session, directory=tmp_path,
        config=None, messages=[], selected_skills=[], mode='ask', task_id=task_id, task_stage='executing',
    ))
    try:
        refused = await gateway.call('ask-with-revision', 'ask_user', {'questions': SAMPLE_QUESTIONS, 'plan': draft})
        expected = 'continuation_status_unknown' if pending_call else 'plan_step_reexecution_required'
        assert refused.error and refused.value['code'] == expected
        assert store.get_task(project_id, task_id) == before

        paused = await gateway.call('pause', 'ask_user', {'questions': SAMPLE_QUESTIONS})
        if pending_call == 'detached':
            assert paused.error and paused.value['code'] == 'continuation_status_unknown'
            assert store.get_task(project_id, task_id) == before
            assert [asset.name for asset in projects.snapshot(project_id).assets] == ['a.md']
            return

        assert paused.error is None and paused.value['status'] == 'waiting_input'
        task = paused.value['task']
        assert task['planRevision'] == 3 and task['confirmedPlanRevision'] is None
        assert task['plan']['steps'] == before['plan']['steps']
        assert task['pendingWrites'] == before['pendingWrites']
        assert task['acceptedReceipts'] == before['acceptedReceipts']
        blocked = await gateway.call('save-while-paused', 'update_plan', draft)
        assert blocked.error and blocked.value['code'] == 'task_waiting_input'
        assert store.finalize_segment(project_id, execution, reply_text='', segment_status='complete') == task
    finally:
        await gateway.close()

    reopened = CreationProjects(LocalProjects(projects.local.repository))
    store = DecisionStore(reopened)
    assert store.get_task(project_id, task_id) == task
    assert reopened.receipt(project_id, UUID(receipt['commandId'])).model_dump(mode='json') == receipt
    paused_decision = paused.value['decision']
    saved = store.submit_answer(project_id, session, paused_decision['requestId'], DecisionAnswerSubmit.model_validate({
        'answers': [{'questionId': 'duration', 'source': 'custom', 'customText': '12 seconds'}],
    }))
    continuation = UUID(saved['continuationId'])
    current = store.claim_continuation(project_id, session, continuation)['task']
    with pytest.raises(ProjectError) as refusal:
        store.save_plan(project_id, continuation, UpdatePlanInput.model_validate(draft))
    assert refusal.value.code == expected
    assert store.get_task(project_id, task_id) == current
    assert [asset.name for asset in reopened.snapshot(project_id).assets] == ['a.md']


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


@pytest.mark.parametrize('status', ['complete', 'interrupted', 'stopped'])
def test_late_finalizer_cannot_change_a_refinement_or_make_old_plan_confirmable(draft_plan, status):
    projects, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    current_turn = uuid4()
    refining = store.begin_task(
        project_id, uuid5(project_id, 'assistant'), current_turn, mode='ask', runtime='codex',
        referenced_asset_ids=[], continue_existing=True,
    )
    assert refining['stage'] == 'planning' and refining['planRevision'] == 1

    assert store.finalize_segment(
        project_id, task_id, reply_text='Late reply', segment_status=status, error='Late status',
    ) == refining
    reopened = DecisionStore(CreationProjects(LocalProjects(projects.local.repository)))
    assert reopened.get_task(project_id, task_id) == refining
    with pytest.raises(ProjectError) as error:
        reopened.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=1))
    assert error.value.code == 'plan_confirmation_required'

    current = reopened.save_plan(project_id, current_turn, UpdatePlanInput(summary='Current plan'))['task']
    assert reopened.finalize_segment(
        project_id, current_turn, reply_text='Current reply', segment_status='complete',
    ) == current
    assert current['stage'] == 'waiting_confirmation' and current['planRevision'] == 2


@pytest.mark.parametrize('status', ['interrupted', 'stopped'])
def test_original_finalizer_leaves_a_user_adjusted_plan_ready_for_confirmation(draft_plan, status):
    projects, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    adjusted = store.adjust_plan(project_id, session, task_id, PlanAdjustInput(planRevision=1, prompt='User draft'))
    assert adjusted['plan']['updatedAtTurnId'] == str(task_id)

    assert store.finalize_segment(
        project_id, task_id, reply_text='', segment_status=status, error='Old error',
    ) == adjusted
    reopened = DecisionStore(CreationProjects(LocalProjects(projects.local.repository)))
    assert reopened.get_task(project_id, task_id) == adjusted
    assert reopened.claim_plan_execution(
        project_id, session, task_id, PlanConfirmInput(planRevision=2), inspect_only=True,
    )['state'] == 'ready'


@pytest.mark.parametrize('status', ['complete', 'interrupted'])
def test_historical_answer_finalizer_leaves_new_answer_claim_intact(draft_plan, status):
    projects, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    older = save_duration_answer(store, project_id, task_id, session)
    store.claim_continuation(project_id, session, older)
    store.mark_model_dispatched(project_id, task_id, older)
    store.record_question(project_id, older, 'follow-up', AskUserInput(questions=SAMPLE_QUESTIONS))
    turn = uuid4()
    store.begin_task(
        project_id, uuid5(project_id, 'assistant'), turn, mode='ask', runtime='codex',
        referenced_asset_ids=[], continue_existing=True,
    )
    current = save_duration_answer(store, project_id, turn, session)
    claimed = store.claim_continuation(project_id, session, current)
    assert claimed['state'] == 'claimed'

    assert store.finalize_segment(
        project_id, older, reply_text='', segment_status=status, error='Old answer failed',
    ) == claimed['task']
    reopened = DecisionStore(CreationProjects(LocalProjects(projects.local.repository)))
    assert reopened.claim_continuation(project_id, session, current)['decision'] == claimed['decision']
    assert reopened.get_task(project_id, task_id) == claimed['task']
    reopened.mark_model_dispatched(project_id, task_id, current)
    revised = reopened.save_plan(project_id, current, UpdatePlanInput(summary='Current answer plan'))['task']
    finalized = reopened.finalize_segment(project_id, current, reply_text='', segment_status='complete')
    assert finalized['planRevision'] == revised['planRevision'] == 2
    assert finalized['stage'] == 'waiting_confirmation'
    assert finalized['pendingContinuationId'] is None


@pytest.mark.parametrize('status', ['complete', 'interrupted'])
def test_finalizer_cannot_make_an_unknown_answer_continuation_retryable_without_a_plan(draft_plan, status):
    projects, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    continuation = save_duration_answer(store, project_id, task_id, session)
    store.claim_continuation(project_id, session, continuation)
    store.mark_model_dispatched(project_id, task_id, continuation)
    reopened = DecisionStore(CreationProjects(LocalProjects(projects.local.repository)))
    task = reopened.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
    assert task['stage'] == 'status_unknown'

    assert reopened.finalize_segment(
        project_id, continuation, reply_text='Late reply', segment_status=status, error='Late status',
    ) == task
    with pytest.raises(ProjectError) as error:
        reopened.claim_continuation(project_id, session, continuation)
    assert error.value.code == 'continuation_status_unknown'


def test_current_pre_dispatch_failure_reopens_approval_without_restoring_the_draft_turn(draft_plan):
    _, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    execution = claim_execution(store, project_id, task_id, session, dispatch=False)
    waiting = store.finalize_segment(
        project_id, execution, reply_text='', segment_status='interrupted', error='Runtime startup failed',
    )
    assert waiting['stage'] == 'waiting_confirmation' and waiting['confirmedPlanRevision'] is None
    assert 'pendingModelTurnId' not in waiting

    assert store.finalize_segment(
        project_id, task_id, reply_text='', segment_status='stopped', error='Late draft status',
    ) == waiting
    assert claim_execution(store, project_id, task_id, session) == execution
    final = store.finalize_segment(project_id, execution, reply_text='', segment_status='complete')
    assert final['stage'] == 'status_unknown'


@pytest.mark.parametrize('next_claimed', [False, True])
def test_finishing_answer_that_asked_a_followup_keeps_the_followup(draft_plan, next_claimed):
    _, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    previous = save_duration_answer(store, project_id, task_id, session)
    store.claim_continuation(project_id, session, previous)
    store.mark_model_dispatched(project_id, task_id, previous)
    followup = store.record_question(project_id, previous, 'follow-up', AskUserInput(questions=SAMPLE_QUESTIONS))
    request_id = followup['decision']['requestId']
    expected = {**followup['task'], 'pendingContinuationId': None}
    if next_claimed:
        saved = store.submit_answer(project_id, session, request_id, DecisionAnswerSubmit.model_validate({
            'answers': [{'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['8s']}],
        }))
        expected = store.claim_continuation(project_id, session, saved['continuationId'])['task']

    assert store.finalize_segment(project_id, previous, reply_text='', segment_status='complete') == expected
    assert store.claim_continuation(project_id, session, previous)['state'] == 'already_completed'
    assert store.get_task(project_id, task_id) == expected


@pytest.mark.parametrize('status', ['complete', 'interrupted', 'stopped'])
@pytest.mark.parametrize('followups', [0, 1, 2], ids=['unrelated', 'direct-followup', 'nested-followup'])
def test_late_answer_finalizer_settles_its_own_receipt_after_followups_finish(draft_plan, status, followups):
    projects, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    older = save_duration_answer(store, project_id, task_id, session)
    store.claim_continuation(project_id, session, older)
    store.mark_model_dispatched(project_id, task_id, older)

    author = older
    if not followups:
        store.save_plan(project_id, older, UpdatePlanInput(summary='First answer draft'))
        author = uuid4()
        store.begin_task(
            project_id, uuid5(project_id, 'assistant'), author, mode='ask', runtime='codex',
            referenced_asset_ids=[], continue_existing=True,
        )
    newer = []
    for _ in range(followups or 1):
        author = save_duration_answer(store, project_id, author, session)
        store.claim_continuation(project_id, session, author)
        store.mark_model_dispatched(project_id, task_id, author)
        newer.append(author)
    store.save_plan(project_id, author, UpdatePlanInput(summary='Follow-up plan'))
    current = store.finalize_segment(project_id, author, reply_text='Done', segment_status='complete')
    assert current['stage'] == 'waiting_confirmation'
    if followups == 2:
        claim_execution(store, project_id, task_id, session, revision=current['planRevision'], dispatch=False)
        current = store.get_task(project_id, task_id)
        assert current['stage'] == 'executing'

    claims = [store.claim_continuation(project_id, session, continuation) for continuation in newer]
    assert claims[-1]['state'] == 'already_completed'
    assert store.finalize_segment(project_id, older, reply_text='', segment_status=status, error='Late status') == current

    reopened = DecisionStore(CreationProjects(LocalProjects(projects.local.repository)))
    assert reopened.get_task(project_id, task_id) == current
    assert [reopened.claim_continuation(project_id, session, continuation) for continuation in newer] == claims
    expected = 'already_completed' if followups else 'already_resuming'
    settled = reopened.claim_continuation(project_id, session, older)
    assert settled['state'] == expected
    assert reopened.finalize_segment(project_id, older, reply_text='', segment_status=status, error='Duplicate') == current
    assert reopened.claim_continuation(project_id, session, older) == settled


def test_historical_execution_finalizer_leaves_new_approval_and_real_receipt_intact(draft_plan):
    from opendirector.domain.creation.base import agent_command_id
    from opendirector.domain.creation.commands import command_fingerprint

    projects, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    previous = claim_execution(store, project_id, task_id, session)
    store.adjust_plan(project_id, session, task_id, PlanAdjustInput(planRevision=1, prompt='New storyboard'))
    current = claim_execution(store, project_id, task_id, session, revision=2)
    active_task = store.get_task(project_id, task_id)
    call_id = f"cli:{step_operation_id(active_task, active_task['plan']['steps'][0])}"
    command = parse_command({
        'type': 'asset.writeText', 'commandId': agent_command_id(current, call_id), 'projectId': project_id,
        'payload': {'name': 'storyboard.md', 'text': 'The revised storyboard.'},
    })
    receipt = projects.execute(command, session=session, source='agent')
    assert receipt.status == 'applied'
    store.record_accepted_receipt(
        project_id, current, call_id, command.model_dump(mode='json'), command_fingerprint(command),
        receipt.model_dump(mode='json'),
    )
    active_task = store.get_task(project_id, task_id)

    assert store.finalize_segment(
        project_id, previous, reply_text='', segment_status='interrupted', error='Old execution failed',
    ) == active_task
    assert active_task['stage'] == 'executing' and active_task['confirmedPlanRevision'] == 2
    done = store.finalize_segment(project_id, current, reply_text='Done', segment_status='complete')
    assert done['stage'] == 'completed' and done['plan']['steps'][0]['status'] == 'completed'
    assert done['acceptedReceipts'] == active_task['acceptedReceipts']
    assert store.finalize_segment(
        project_id, current, reply_text='', segment_status='interrupted', error='Late duplicate',
    ) == done
    reopened_projects = CreationProjects(LocalProjects(projects.local.repository))
    assert DecisionStore(reopened_projects).get_task(project_id, task_id) == done
    assert reopened_projects.receipt(project_id, command.commandId) == receipt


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
@pytest.mark.parametrize('action', ['adjust', 'finish', 'pause'])
async def test_known_revision_rejection_allows_adjustment_and_retry(draft_plan, action):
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
    adjustment = PlanAdjustInput(planRevision=1)
    if action == 'pause':
        before = store.get_task(project_id, task_id)
        continuation = save_duration_answer(store, project_id, turn, session)
        paused = store.get_task(project_id, task_id)
        assert paused['planRevision'] == 2 and paused['confirmedPlanRevision'] is None
        assert paused['plan']['steps'] == before['plan']['steps']
        assert paused['acceptedReceipts'] == before['acceptedReceipts']
        receipt, = paused['acceptedReceipts']
        assert receipt['callId'] == f'cli:{operation_id}' and receipt['status'] == 'rejected'
        adjustment = PlanAdjustInput(planRevision=2, expectedTurnId=continuation, retainStepIds=[])
    elif action == 'finish':
        failed = store.finalize_segment(project_id, turn, reply_text='Revision conflict', segment_status='complete')
        assert failed['stage'] == 'execution_failed' and failed['plan']['steps'][0]['status'] == 'failed'
    assert not store.get_task(project_id, task_id)['pendingWrites']
    edited = store.adjust_plan(project_id, session, task_id, adjustment)
    revised_step = edited['plan']['steps'][0]
    assert revised_step['status'] == 'pending' and step_operation_id(edited, revised_step) != operation_id
    retry_turn = claim_execution(store, project_id, task_id, session, revision=edited['planRevision'])
    arguments['expectedVersions'][0]['revision'] = projects.snapshot(project_id).canvasItems[0].revision
    retry = await tools.execute(project_id, retry_turn, session, f'cli:{step_operation_id(edited, revised_step)}',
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
    async with gateway._rw_lock.write_lock():
        queued = asyncio.create_task(gateway.call('queued', 'execute_command', {
            'type': 'asset.writeText', 'payload': {'name': 'old.md', 'text': 'old'},
        }))
        await asyncio.sleep(0)
        revised = store.save_plan(project_id, turn_id, UpdatePlanInput(summary='Write B', steps=['Write B']))['task']
        assert revised['planRevision'] == 2 and revised['confirmedPlanRevision'] is None
    rejected = await queued
    assert rejected.value['code'] == 'plan_confirmation_required'
    with pytest.raises(ProjectError) as stale:
        store.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=1))
    assert stale.value.code == 'plan_revision_stale'
    assert store.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=2))['state'] == 'claimed'
    assert store.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=2))['state'] == 'already_executing'
    assert not projects.snapshot(project_id).assets
    await gateway.close()


@pytest.mark.parametrize('adjusted', [None, 'late_receipt', 'restart'])
def test_disk_recovery_after_one_of_two_writes_commits(tmp_path, draft_plan, adjusted):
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

    if adjusted:
        revised = store.adjust_plan(project_id, session, task_id, PlanAdjustInput(planRevision=1))
        assert revised['planRevision'] == 2 and revised['pendingWrites']
        assert step_operation_id(revised, revised['plan']['steps'][0]) == step_operation_id(task, task['plan']['steps'][0])
    if adjusted == 'late_receipt':
        store.record_accepted_receipt(
            project_id, turn_id, call_id, command.model_dump(mode='json'), command_fingerprint(command),
            receipt.model_dump(mode='json'),
        )
        assert store.get_task(project_id, task_id)['plan']['steps'][0]['status'] == 'completed'

    restarted = CreationProjects(LocalProjects(tmp_path))
    restored = DecisionStore(restarted).public_state(project_id, conversation_id)['tasks'][0]
    assert restored['stage'] == ('waiting_confirmation' if adjusted else 'status_unknown')
    assert [step['status'] for step in restored['plan']['steps']] == ['completed', 'pending']
    assert restored['pendingWrites'] == []
    assert [record['commandId'] for record in restored['acceptedReceipts']] == [str(command_id)]
    assert restarted.receipt(project_id, command_id) == receipt
    assert [asset.name for asset in restarted.snapshot(project_id).assets] == ['a.md']


@pytest.mark.anyio
@pytest.mark.parametrize('mode', ['ask', 'auto'])
async def test_inspection_replay_after_gateway_recreation(project, tmp_path, mode):
    projects, pid, session = project
    store = DecisionStore(projects)
    tid = uuid4()
    store.begin_task(pid, uuid5(pid, 'assistant'), tid, mode=mode, runtime='codex', referenced_asset_ids=[])
    store.save_plan(pid, tid, UpdatePlanInput(summary='Review', steps=[
        {'content': 'Verify audio', 'kind': 'inspection'}, {'content': 'Verify video', 'kind': 'inspection'},
    ]))
    turn = claim_execution(store, pid, tid, session) if mode == 'ask' else tid
    task = store.get_task(pid, tid)
    step = task['plan']['steps'][0]
    call_id = f'cli:{step_operation_id(task, step)}'

    async def inspect(summary, step_id=step['id']):
        business = AgentTools(CreationProjects(LocalProjects(tmp_path)), None, ModelConfigs(tmp_path))
        gateway = ToolGateway(business, RunContext(
            runtime='codex', project_id=pid, turn_id=turn, session=session, directory=tmp_path,
            config=None, messages=[], selected_skills=[], mode=mode, task_id=tid, task_stage=task['stage'],
        ))
        try:
            return await gateway.call(call_id, 'complete_step', {'stepId': step_id, 'summary': summary})
        finally:
            await gateway.close()

    first = await inspect('pass')
    assert first.error is None and first.value['status'] == 'completed'
    entry, = first.value['task']['acceptedReceipts']
    assert entry['callId'] == call_id and entry['receipt']['summary'] == 'pass'
    assert (await inspect('pass')).value == first.value
    mismatch = await inspect('pass', task['plan']['steps'][1]['id'])
    assert mismatch.error and mismatch.value['code'] == 'command_conflict'
    conflict = await inspect('failed')
    assert conflict.error and conflict.value['code'] == 'command_conflict'
    with pytest.raises(ProjectError) as caught:
        store.record_step_completion(pid, turn, call_id, 'complete_step', 'failed', step_id=step['id'])
    assert (caught.value.status, caught.value.code) == (409, 'command_conflict')
    assert DecisionStore(CreationProjects(LocalProjects(tmp_path))).get_task(pid, tid) == first.value['task']

    if mode == 'auto':
        revised = store.adjust_plan(pid, session, tid, PlanAdjustInput(
            planRevision=1, steps=[{'content': 'Verify video', 'kind': 'inspection'}], retainStepIds=[],
        ))
        detached = await inspect('pass')
        assert detached.error and detached.value['code'] == 'command_conflict'
        assert store.get_task(pid, tid) == revised


@pytest.mark.anyio
@pytest.mark.parametrize('mode', ['ask', 'auto'])
@pytest.mark.parametrize('kind', ['read', 'inspection'])
async def test_step_operation_kind_survives_gateway_recreation(project, tmp_path, mode, kind):
    projects, pid, session = project
    store = DecisionStore(projects)
    tid = uuid4()
    store.begin_task(pid, uuid5(pid, 'assistant'), tid, mode=mode, runtime='codex', referenced_asset_ids=[])
    store.save_plan(pid, tid, UpdatePlanInput(summary='Review', steps=[{'content': 'Review', 'kind': kind}]))
    turn = claim_execution(store, pid, tid, session) if mode == 'ask' else tid
    task = store.get_task(pid, tid)
    step, = task['plan']['steps']

    async def call(name, arguments):
        tools = AgentTools(CreationProjects(LocalProjects(tmp_path)), None, ModelConfigs(tmp_path))
        gateway = ToolGateway(tools, RunContext(
            runtime='codex', project_id=pid, turn_id=turn, session=session, directory=tmp_path,
            config=None, messages=[], selected_skills=[], mode=mode, task_id=tid, task_stage=task['stage'],
        ))
        try:
            return await gateway.call(f"cli:{step['operationId']}", name, arguments)
        finally:
            await gateway.close()

    read = ('read_project', {})
    inspect = ('complete_step', {'stepId': step['id'], 'summary': 'Verified'})
    action = read if kind == 'read' else inspect
    if kind == 'inspection':
        wrong = await call(*read)
        assert wrong.error and wrong.value['code'] == 'command_conflict'
        assert store.get_task(pid, tid) == task
    assert (await call(*action)).error is None
    verified = store.get_task(pid, tid)
    assert verified['acceptedReceipts'][0]['status'] == 'verified'
    write = ('execute_command', {'type': 'asset.writeText', 'payload': {'name': 'other.md', 'text': 'Unexpected'}})
    conflict = await call(*write)
    assert conflict.error and conflict.value['code'] == 'command_conflict'
    assert (await call(*action)).error is None
    assert store.get_task(pid, tid) == verified and not projects.snapshot(pid).assets
    if mode == 'auto':
        revised = store.adjust_plan(pid, session, tid, PlanAdjustInput(
            planRevision=1, steps=['Write notes'], retainStepIds=[],
        ))
        detached = await call(*write)
        assert detached.error and detached.value['code'] == 'command_conflict'
        assert store.get_task(pid, tid) == revised and not projects.snapshot(pid).assets


def read_step_gateway(project, tmp_path, mode):
    from test_creation_assets import import_asset

    projects, pid, session = project
    asset, _, _ = import_asset(project)
    store = DecisionStore(projects)
    tid = uuid4()
    store.begin_task(pid, uuid5(pid, 'assistant'), tid, mode=mode, runtime='codex', referenced_asset_ids=[])
    store.save_plan(pid, tid, UpdatePlanInput(summary='Review', steps=[{'content': 'Review', 'kind': 'read'}]))
    turn = claim_execution(store, pid, tid, session) if mode == 'ask' else tid
    task = store.get_task(pid, tid)
    step, = task['plan']['steps']

    async def call(name, arguments):
        tools = AgentTools(CreationProjects(LocalProjects(tmp_path)), None, ModelConfigs(tmp_path))
        gateway = ToolGateway(tools, RunContext(
            runtime='codex', project_id=pid, turn_id=turn, session=session, directory=tmp_path,
            config=None, messages=[], selected_skills=[], mode=mode, task_id=tid, task_stage=task['stage'],
        ))
        gateway.execution_directory = tmp_path
        try:
            return await gateway.call(f"cli:{step['operationId']}", name, arguments)
        finally:
            await gateway.close()

    download = {'assetId': str(asset.id), 'revision': asset.revision, 'path': 'a.png'}
    return call, download, lambda: store.get_task(pid, tid)


@pytest.mark.anyio
@pytest.mark.parametrize('mode', ['ask', 'auto'])
@pytest.mark.parametrize('change', ['view', 'tool', 'path'])
async def test_cli_read_identity_survives_gateway_recreation(project, tmp_path, mode, change):
    call, download, get_task = read_step_gateway(project, tmp_path, mode)
    if change == 'path':
        invalid = await call('asset_download', {**download, 'revision': 0})
        assert invalid.error and not (tmp_path / 'a.png').exists()
        original = ('asset_download', download)
    else:
        original = ('read_project', {'view': 'summary'})
    first = await call(*original)
    assert first.error is None
    verified = get_task()
    if change == 'path':
        (tmp_path / 'a.png').unlink()
    if change == 'view':
        conflict = await call('read_project', {'view': 'full'})
    else:
        conflict = await call('asset_download', {**download, 'path': 'b.png'})
    assert conflict.error and conflict.value['code'] == 'command_conflict'
    assert not (tmp_path / 'b.png').exists()
    assert (await call(*original)).value == first.value
    assert not (tmp_path / 'a.png').exists()
    assert get_task() == verified


@pytest.mark.anyio
@pytest.mark.parametrize('mode', ['ask', 'auto'])
@pytest.mark.parametrize('tool', ['asset_download', 'timeline_package_export'])
@pytest.mark.parametrize('reopen', [False, True])
async def test_read_output_survives_interrupted_receipt_save(project, tmp_path, monkeypatch, mode, tool, reopen):
    projects, pid, session = project
    call, request, get_task = read_step_gateway(project, tmp_path, mode)
    if tool == 'timeline_package_export':
        document = dict(id=uuid4(), projectId=pid, kind='timeline', data=dict(
            width=640, height=360, fps=24, tracks=[dict(id='visual', kind='visual', title='Visual')],
        ))
        assert send(projects, pid, 'editor.create', session=session, document=document).status == 'applied'
        request = dict(editorId=str(document['id']), revision=1, path='a.timeline.zip')
    output = tmp_path / request['path']
    save = DecisionStore._write_raw

    def interrupt(self, directory, data, **kwargs):
        if output.exists() and any(task['acceptedReceipts'] for task in data['tasks'].values()):
            raise OSError('interrupted receipt save')
        return save(self, directory, data, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(DecisionStore, '_write_raw', interrupt)
        assert (await call(tool, request)).error
    original = get_task()
    assert output.stat().st_size and not original['acceptedReceipts']
    if mode == 'auto':
        revised = DecisionStore(projects).adjust_plan(pid, session, original['taskId'], PlanAdjustInput(
            planRevision=1, retainStepIds=['step-1'], steps=['New', dict(content='Review', kind='read')],
        ))
        assert revised['plan']['steps'][1]['operationId'] == original['plan']['steps'][0]['operationId']
    if reopen:
        store = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
        conversation = uuid5(pid, 'assistant')
        active = UUID(original['executionContinuationId'] if mode == 'ask' else original['taskId'])
        assert not store.public_state(pid, conversation, active)['tasks'][0]['acceptedReceipts']
        preview, = store.public_state(pid, conversation, read_only=True)['tasks']
        assert not preview.get('pendingReads') and preview['acceptedReceipts'][0]['status'] == 'verified'
        assert not get_task()['acceptedReceipts']
        restored, = store.public_state(pid, conversation)['tasks']
        assert restored['acceptedReceipts'] == preview['acceptedReceipts']
        assert not restored.get('pendingReads')
        entry, = restored['acceptedReceipts']
        assert entry['turnId'] == str(active) and entry['status'] == 'verified'
        assert restored['plan']['steps'][-1]['status'] == 'completed'
        if mode == 'ask':
            assert restored['stage'] == 'completed'
        else:
            assert restored['plan']['steps'][0]['status'] == 'pending'
        output.unlink()
    other = 'b' + output.name[1:]
    conflict = await call(tool, {**request, 'path': other})
    assert conflict.value.get('code') == 'command_conflict' and not (tmp_path / other).exists()
    assert (await call('read_project', {'view': 'summary'})).value.get('code') == 'command_conflict'
    replay = await call(tool, request)
    assert replay.error is None and replay.value['path'] == output.name
    if reopen:
        assert not output.exists()
    task = get_task()
    receipt, = task['acceptedReceipts']
    assert receipt['receipt']['stepId'] == task['plan']['steps'][-1]['id']
    assert task['plan']['steps'][-1]['status'] == 'completed'


@pytest.mark.anyio
@pytest.mark.parametrize('mode', ['ask', 'auto'])
async def test_unconfirmed_read_output_cannot_be_dispatched_again(project, tmp_path, monkeypatch, mode):
    from opendirector.agent import decisions

    call, request, get_task = read_step_gateway(project, tmp_path, mode)
    output = tmp_path / request['path']
    save = decisions.durable_json

    def interrupt(path, data, **kwargs):
        if output.exists():
            raise OSError('interrupted result save')
        return save(path, data, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(decisions, 'durable_json', interrupt)
        assert (await call('asset_download', request)).error
    assert output.stat().st_size
    output.unlink()
    retry = await call('asset_download', request)
    assert retry.value['code'] == 'continuation_status_unknown' and not output.exists()
    changed = await call('asset_download', {**request, 'path': 'b.png'})
    assert changed.value['code'] == 'command_conflict' and not (tmp_path / 'b.png').exists()
    pid = project[1]
    store = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    restored, = store.public_state(pid, uuid5(pid, 'assistant'))['tasks']
    assert restored['pendingReads'] and not restored['acceptedReceipts']
    assert restored['plan']['steps'][0]['status'] == 'pending'
    retry = await call('asset_download', request)
    assert retry.value['code'] == 'continuation_status_unknown' and not output.exists()
    assert not get_task()['acceptedReceipts']


@pytest.mark.anyio
@pytest.mark.parametrize('mode', ['ask', 'auto'])
@pytest.mark.parametrize('image', [True, False])
async def test_motion_read_replays_full_inspection_once(project, tmp_path, monkeypatch, mode, image):
    from base64 import b64encode
    from unittest.mock import Mock
    from test_creation_assets import png

    projects, pid, session = project
    tools = AgentTools(projects, None, ModelConfigs(tmp_path))
    edit = await tools.execute(pid, uuid4(), session, 'edit', 'motion_edit',
                               dict(action='save_files', x=0, y=0, html='<div>Title</div>'), [], None,
                               execution_directory=tmp_path)
    call, _, get_task = read_step_gateway(project, tmp_path, mode)
    render = Mock(return_value=dict(ok=True, mode='filmstrip', frames=[{'time': 0}], legibility={},
                                    diagnostics=[{'code': 'overlap'}],
                                    filmstripDataUrl='data:image/png;base64,' + b64encode(png()).decode()))
    monkeypatch.setattr('opendirector.application.motion.motion_web_render.inspect_web_motion_frames', render)
    request = dict(editorId=edit['editorId'], outputDir='sheets', includeImage=image)
    first = await call('motion_inspect', request)
    assert first.error is None and first.value['frames'] and first.value['diagnostics']
    assert ('filmstripDataUrl' in first.value) == image
    assert (await call('motion_inspect', request)).value == first.value
    render.assert_called_once()
    assert len(list((tmp_path / 'sheets').iterdir())) == 1
    assert 'base64' not in json.dumps(get_task())


@pytest.mark.anyio
@pytest.mark.parametrize('mode', ['ask', 'auto'])
async def test_blocked_precheck_keeps_read_pending(tmp_path, mode):
    from test_agent_observability_and_queries import _seed_multi_shot_project

    ctx = _seed_multi_shot_project(tmp_path)
    projects, pid, session = ctx['projects'], ctx['project_id'], str(uuid4())
    projects.open(pid, session)
    call, _, get_task = read_step_gateway((projects, pid, session), tmp_path, mode)
    result = await call('query', {'type': 'generation.precheck', 'specIds': [str(ctx['missing_model_spec_id'])]})
    assert result.error is None and result.value['allReady'] is False
    task = get_task()
    assert not task['acceptedReceipts'] and task['plan']['steps'][0]['status'] == 'pending'


@pytest.mark.anyio
@pytest.mark.parametrize('mode', ['ask', 'auto'])
async def test_concurrent_gateways_cannot_redirect_read_step_download(project, tmp_path, monkeypatch, mode):
    from threading import Event
    from opendirector.application.library import creation_assets
    from test_creation_assets import png

    projects, pid, session = project
    call, download, get_task = read_step_gateway(project, tmp_path, mode)
    task = get_task()
    original, = task['plan']['steps']
    started, release = Event(), Event()
    copy = creation_assets.copy_verified_asset

    def pause_first_copy(*args, **kwargs):
        if not started.is_set():
            started.set()
            assert release.wait(10)
        return copy(*args, **kwargs)

    async def reject_redirect(path):
        conflict = await asyncio.wait_for(call('asset_download', {**download, 'path': path}), 5)
        assert conflict.error and conflict.value['code'] == 'command_conflict'
        assert not (tmp_path / path).exists()

    monkeypatch.setattr(creation_assets, 'copy_verified_asset', pause_first_copy)
    pending = asyncio.create_task(call('asset_download', download))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        await reject_redirect('b.png')
        DecisionStore(projects).adjust_plan(pid, session, task['taskId'], PlanAdjustInput(
            planRevision=1, retainStepIds=[], steps=['New'],
        ))
        await reject_redirect('c.png')
        if mode == 'auto':
            write = await asyncio.wait_for(call('execute_command', {
                'type': 'asset.writeText', 'payload': {'name': 'other.md', 'text': 'Unexpected'},
            }), 5)
            assert write.error and write.value['code'] == 'command_conflict'
            assert len(projects.snapshot(pid).assets) == 1
    finally:
        release.set()
        first = await asyncio.wait_for(pending, 5)
    assert first.error is None and first.value['path'] == 'a.png'
    assert (tmp_path / 'a.png').read_bytes() == png()
    await reject_redirect('d.png')
    revised = get_task()
    receipt, = revised['acceptedReceipts']
    assert receipt['status'] == 'verified' and receipt['receipt']['stepId'] == original['id']
    assert receipt['callId'] == f"cli:{original['operationId']}"
    replacement, = revised['plan']['steps']
    assert replacement['status'] == 'pending'
    assert step_operation_id(revised, replacement) != step_operation_id(task, original)


@pytest.mark.anyio
@pytest.mark.parametrize('mode', ['ask', 'auto'])
@pytest.mark.parametrize('motion_first', [False, True])
async def test_cli_write_identity_survives_gateway_recreation(project, tmp_path, mode, motion_first):
    projects, pid, session = project
    store = DecisionStore(projects)
    tid = uuid4()
    store.begin_task(pid, uuid5(pid, 'assistant'), tid, mode=mode, runtime='codex', referenced_asset_ids=[])
    store.save_plan(pid, tid, UpdatePlanInput(summary='Create', steps=[{'content': 'Write', 'kind': 'write'}]))
    turn = claim_execution(store, pid, tid, session) if mode == 'ask' else tid
    task = store.get_task(pid, tid)
    operation = step_operation_id(task, task['plan']['steps'][0])

    async def write(motion):
        business = AgentTools(CreationProjects(LocalProjects(tmp_path)), None, ModelConfigs(tmp_path))
        gateway = ToolGateway(business, RunContext(
            runtime='codex', project_id=pid, turn_id=turn, session=session, directory=tmp_path,
            config=None, messages=[], selected_skills=[], mode=mode, task_id=tid, task_stage=task['stage'],
        ))
        try:
            if motion:
                return await gateway.call(f'cli:{operation}', 'motion_edit', {
                    'action': 'save_files', 'html': '<div>Scene</div>', 'operationId': str(operation),
                })
            return await gateway.call(f'cli:{operation}', 'execute_command', {
                'type': 'asset.writeText', 'payload': {'name': 'scene.md', 'text': 'Scene'},
            })
        finally:
            await gateway.close()

    first = await write(motion_first)
    assert first.error is None and first.value['status'] == 'applied'
    accepted = store.get_task(pid, tid)
    conflict = await write(not motion_first)
    assert conflict.error and conflict.value['code'] == 'command_conflict'
    assert (await write(motion_first)).value == first.value
    reopened = CreationProjects(LocalProjects(tmp_path))
    assert DecisionStore(reopened).get_task(pid, tid) == accepted
    snapshot = reopened.snapshot(pid)
    assert (len(snapshot.assets), len(snapshot.editorDocuments)) == ((0, 1) if motion_first else (1, 0))


def test_read_cannot_adopt_a_prior_write_receipt(draft_plan):
    projects, tools, pid, tid, session = draft_plan(({'content': 'Read project', 'kind': 'read'},))
    store = tools.decisions
    turn = claim_execution(store, pid, tid, session)
    step, = store.get_task(pid, tid)['plan']['steps']
    call_id = f"cli:{step['operationId']}"
    command = {'commandId': str(uuid4()), 'type': 'asset.writeText'}
    store.record_accepted_receipt(pid, turn, call_id, command, 'original', {'status': 'applied'})
    before = store.get_task(pid, tid)
    reopened = DecisionStore(CreationProjects(LocalProjects(projects.local.repository)))
    with pytest.raises(ProjectError) as conflict:
        reopened.record_step_completion(pid, turn, call_id, 'read_project', 'completed')
    assert conflict.value.code == 'command_conflict'
    assert reopened.get_task(pid, tid) == before and step['status'] == 'pending'


@pytest.mark.parametrize('retryable', [False, True])
def test_cli_write_binding_before_acceptance(draft_plan, retryable):
    projects, tools, pid, tid, session = draft_plan()
    store = tools.decisions
    turn = claim_execution(store, pid, tid, session)
    call_id = f'cli:{uuid4()}'
    command = {'commandId': str(uuid4()), 'type': 'asset.writeText'}
    store.record_pending_write(pid, turn, call_id, command, 'original')
    if retryable:
        store.record_pre_write_failure(pid, turn, call_id, command, 'original', 'unavailable')
    before = store.get_task(pid, tid)
    reopened = DecisionStore(CreationProjects(LocalProjects(projects.local.repository)))
    with pytest.raises(ProjectError) as conflict:
        reopened.record_pending_write(pid, turn, call_id, {**command, 'commandId': str(uuid4())}, 'original')
    assert conflict.value.code == 'command_conflict'
    with pytest.raises(ProjectError) as read:
        reopened.record_step_completion(pid, turn, call_id, 'read_project', 'completed')
    assert read.value.code == 'command_conflict'
    assert reopened.get_task(pid, tid) == before
    if retryable:
        assert reopened.record_pending_write(pid, turn, call_id, command, 'original') is None
    else:
        with pytest.raises(ProjectError) as uncertain:
            reopened.record_pending_write(pid, turn, call_id, command, 'original')
        assert uncertain.value.code == 'continuation_status_unknown'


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
        call_id = f"cli:{steps[0]['operationId']}" if use_step_id else f'cli:{uuid4()}'
        invalid = await gateway.call(call_id, 'execute_command', {
            'type': 'asset.writeText', 'payload': {'name': 'storyboard.csv', 'text': 'A short scene'},
        })
        assert invalid.release_id and invalid.value['code'] == 'invalid_input'
        assert business.decisions.get_task(pid, turn) == task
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
@pytest.mark.parametrize('ending', ['interrupted', 'stopped'])
async def test_finalized_execution_revokes_writes_before_reconciliation(draft_plan, ending):
    projects, tools, project_id, task_id, session = draft_plan()
    store = tools.decisions
    turn = claim_execution(store, project_id, task_id, session)
    store.finalize_segment(project_id, turn, reply_text='', segment_status=ending)
    reopened = CreationProjects(LocalProjects(projects.local.repository))
    tools = AgentTools(reopened, None, ModelConfigs(projects.local.repository))
    with pytest.raises(ProjectError) as denied:
        await tools.execute(project_id, turn, session, 'late-write', 'execute_command', {
            'type': 'asset.writeText', 'payload': {'name': 'late.md', 'text': 'Write after turn closure'},
        }, [], None, 'codex')
    assert denied.value.code == 'plan_confirmation_required'
    task = tools.decisions.get_task(project_id, task_id)
    assert (task['stage'], task['confirmedPlanRevision']) == ('status_unknown', 1)
    assert not reopened.snapshot(project_id).assets


@pytest.mark.anyio
@pytest.mark.parametrize('mutation', ['motion_edit', 'motion_render'])
async def test_revoked_execution_cannot_change_motion(draft_plan, mutation):
    projects, tools, project_id, task_id, session = draft_plan(('Edit Motion',))
    store = tools.decisions
    old = claim_execution(store, project_id, task_id, session)
    store.adjust_plan(project_id, session, task_id, PlanAdjustInput(planRevision=1, prompt='Revise Motion'))
    turn = claim_execution(store, project_id, task_id, session, revision=2)
    edit = {'action': 'save_files', 'html': '<div>Hello</div>'}
    arguments = edit if mutation == 'motion_edit' else {'publishItemId': str(uuid4())}
    before = projects.snapshot(project_id)
    with pytest.raises(ProjectError) as denied:
        await tools.execute(project_id, old, session, 'old-motion', mutation, arguments, [], None, 'codex')
    assert (denied.value.status, denied.value.code) == (409, 'plan_confirmation_required')
    assert projects.snapshot(project_id) == before
    updated = await tools.execute(project_id, turn, session, 'current-motion', 'motion_edit', edit, [], None, 'codex')
    assert updated['status'] == 'applied'
    assert len(projects.snapshot(project_id).editorDocuments) == 1


@pytest.mark.anyio
async def test_motion_edit_conflict_stays_unresolved_after_reopen(draft_plan):
    projects, tools, project_id, task_id, session = draft_plan(('Create Motion document',))
    store = tools.decisions
    turn = claim_execution(store, project_id, task_id, session)
    task = store.get_task(project_id, task_id)
    step_id = step_operation_id(task, task['plan']['steps'][0])
    arguments = {'action': 'save_files', 'html': '<div>Old scene</div>', 'operationId': str(uuid4())}
    original = await tools.execute(project_id, uuid4(), session, 'original', 'motion_edit', arguments, [], None, 'codex')
    assert original['status'] == 'applied'
    changed = {**arguments, 'html': '<div>New scene</div>'}
    with pytest.raises(ProjectError) as conflict:
        await tools.execute(project_id, turn, session, f'cli:{step_id}', 'motion_edit', changed, [], None, 'codex')
    assert conflict.value.code == 'command_conflict'

    reopened = CreationProjects(LocalProjects(projects.local.repository))
    restored = DecisionStore(reopened).public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
    assert (restored['stage'], restored['plan']['steps'][0]['status']) == ('status_unknown', 'pending')
    assert not restored['acceptedReceipts']
    pending, = restored['pendingWrites']
    assert pending['commandId'] == arguments['operationId'] and pending['callId'] == f'cli:{step_id}'
    snapshot = reopened.snapshot(project_id).model_dump_json()
    assert 'Old scene' in snapshot and 'New scene' not in snapshot


@pytest.mark.anyio
@pytest.mark.parametrize('interruption', [None, 'after_acknowledgement', 'after_dispatch'])
async def test_motion_edit_receipt_completes_explicit_step_after_reopen(draft_plan, monkeypatch, interruption):
    projects, tools, project_id, task_id, session = draft_plan(('Create Motion document',))
    store = tools.decisions
    turn = claim_execution(store, project_id, task_id, session)
    task = store.get_task(project_id, task_id)
    operation = step_operation_id(task, task['plan']['steps'][0])
    arguments = {'action': 'save_files', 'html': '<div>Motion scene</div>', 'operationId': str(operation)}

    async def edit():
        return await tools.execute(project_id, turn, session, f'cli:{operation}', 'motion_edit', arguments, [], None, 'codex')

    if interruption == 'after_acknowledgement':
        with monkeypatch.context() as failure:
            def fail_acknowledgement(*args):
                raise OSError('Lost the Agent receipt after committing Motion')
            failure.setattr(store, 'record_accepted_receipt', fail_acknowledgement)
            with pytest.raises(OSError):
                await edit()
        assert store.get_task(project_id, task_id)['pendingWrites']
    elif interruption == 'after_dispatch':
        execute = projects.execute

        def lose_dispatch_response(*args, **kwargs):
            execute(*args, **kwargs)
            raise OSError('Motion write committed before the response failed')

        monkeypatch.setattr(projects, 'execute', lose_dispatch_response)
        with pytest.raises(OSError, match='committed before the response failed'):
            await edit()
        journal = store.get_task(project_id, task_id)
        assert not journal['pendingWrites'] and journal['acceptedReceipts'][0]['status'] == 'applied'
    else:
        first = await edit()
        assert first['status'] == 'applied'
        assert await edit() == first
        changed = {**arguments, 'html': '<div>Different scene</div>'}
        with pytest.raises(ProjectError) as conflict:
            await tools.execute(project_id, turn, session, f'cli:{operation}', 'motion_edit', changed, [], None, 'codex')
        assert conflict.value.code == 'command_conflict'

    reopened = CreationProjects(LocalProjects(projects.local.repository))
    restored = DecisionStore(reopened).public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
    assert restored['stage'] == 'completed' and restored['plan']['steps'][0]['status'] == 'completed'
    receipt, = restored['acceptedReceipts']
    assert receipt['status'] == 'applied' and receipt['commandId'] == str(operation)
    assert len(reopened.snapshot(project_id).editorDocuments) == 1


@pytest.mark.anyio
@pytest.mark.parametrize('interruption', [None, 'after_publication', 'after_asset_import'])
async def test_motion_publication_recovers_only_proven_effects(tmp_path, draft_plan, monkeypatch, interruption):
    from opendirector.application.motion.motion_web_render import motion_web_render_manager
    from test_tool_tasks import mp4

    projects, tools, project_id, task_id, session = draft_plan(('Publish Motion output',))
    source = await tools.execute(project_id, uuid4(), session, 'create-source', 'motion_edit', {
        'action': 'save_files', 'html': '<div>Source scene</div>', 'x': 0, 'y': 0,
        'duration': 1, 'fps': 24, 'width': 320, 'height': 240,
    }, [], None, 'codex')
    assert source['status'] == 'applied'
    media_path = tmp_path / 'rendered.mp4'
    media_path.write_bytes(mp4(size='320x240'))
    monkeypatch.setattr(motion_web_render_manager, 'start_job', lambda **kwargs: {'jobId': 'fixture', 'status': 'done'})
    monkeypatch.setattr(motion_web_render_manager, 'get_video_path', lambda *args, **kwargs: media_path)
    store = tools.decisions
    turn = claim_execution(store, project_id, task_id, session)
    task = store.get_task(project_id, task_id)
    operation = step_operation_id(task, task['plan']['steps'][0])

    async def publish():
        return await tools.execute(project_id, turn, session, f'cli:{operation}', 'motion_render', {
            'publishItemId': source['itemId'], 'operationId': str(operation),
        }, [], None, 'codex')

    with monkeypatch.context() as failure:
        if interruption == 'after_publication':
            def lose_receipt(*args):
                raise OSError('Lost the Agent publication receipt')
            failure.setattr(store, 'record_accepted_receipt', lose_receipt)
        elif interruption == 'after_asset_import':
            execute = projects.execute
            def interrupt_publication(command, **kwargs):
                if command.type == 'canvas.publishMedia':
                    raise OSError('Interrupted after importing rendered asset')
                return execute(command, **kwargs)
            failure.setattr(projects, 'execute', interrupt_publication)
        if interruption:
            with pytest.raises(OSError):
                await publish()
        else:
            published = await publish()
            assert published['status'] == 'applied'
            replayed = await publish()
            assert replayed['replayed'] and replayed['assetId'] == published['assetId']

    reopened = CreationProjects(LocalProjects(projects.local.repository))
    registered = reopened.receipt(project_id, uuid5(operation, 'motion-import'))
    assert registered.status == 'applied' and len(reopened.snapshot(project_id).assets) == 1
    restored = DecisionStore(reopened).public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
    if interruption == 'after_asset_import':
        assert (restored['stage'], restored['plan']['steps'][0]['status']) == ('status_unknown', 'pending')
        assert len(restored['pendingWrites']) == 1 and len(reopened.snapshot(project_id).canvasItems) == 1
    else:
        assert (restored['stage'], restored['plan']['steps'][0]['status']) == ('completed', 'completed')
        assert not restored['pendingWrites'] and len(reopened.snapshot(project_id).canvasItems) == 2
        receipt, = restored['acceptedReceipts']
        assert receipt['status'] == 'applied' and receipt['commandId'] == str(operation)


@pytest.mark.anyio
@pytest.mark.parametrize('bad_reference', ['not-a-uuid', '00000000-0000-4000-8000-000000000001'], ids=['malformed', 'foreign'])
async def test_reference_rejection_does_not_complete_a_read_step(draft_plan, tmp_path, bad_reference):
    _, tools, project_id, task_id, session = draft_plan(({'content': 'Read project references', 'kind': 'read'},))
    store = tools.decisions
    turn = claim_execution(store, project_id, task_id, session)
    task = store.get_task(project_id, task_id)
    call_id = f"cli:{step_operation_id(task, task['plan']['steps'][0])}"
    gateway = ToolGateway(tools, RunContext(
        runtime='codex', project_id=project_id, turn_id=turn, session=session, directory=tmp_path,
        config=None, messages=[], selected_skills=[], mode='ask', task_id=task_id, task_stage='executing',
    ))
    try:
        rejected = await gateway.call(call_id, 'read_project', {'referenceIds': [bad_reference]})
        assert rejected.error and store.get_task(project_id, task_id) == task
        corrected = await gateway.call(call_id, 'read_project', {})
        if bad_reference == 'not-a-uuid':
            assert rejected.release_id and corrected.error is None
            assert store.get_task(project_id, task_id)['plan']['steps'][0]['status'] == 'completed'
            final = store.finalize_segment(project_id, turn, reply_text='', segment_status='complete')
            assert final['stage'] == 'completed' and final['acceptedReceipts'][0]['status'] == 'verified'
        else:
            assert rejected.value['code'] == 'reference_invalid' and not rejected.release_id
            assert corrected.value['code'] == 'command_conflict'
            assert not store.get_task(project_id, task_id)['acceptedReceipts']
    finally:
        await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('observation', ['rejected_read', 'write_under_read_id'])
async def test_read_step_requires_a_successful_read_receipt(draft_plan, observation):
    projects, tools, project_id, task_id, session = draft_plan(({'content': 'Read project', 'kind': 'read'},))
    store = tools.decisions
    turn = claim_execution(store, project_id, task_id, session)
    task = store.get_task(project_id, task_id)
    call_id = f"cli:{step_operation_id(task, task['plan']['steps'][0])}"
    if observation == 'rejected_read':
        item_id = uuid4()
        assert send(projects, project_id, 'canvas.show', session=session, item=dict(
            id=item_id, projectId=project_id, kind='text', title='Source',
            position=dict(x=0, y=0), binding=dict(role='empty'),
        )).status == 'applied'
        rejected = send(projects, project_id, 'canvas.hide', session=session, itemId=item_id,
                        versions=[dict(objectType='canvas_item', id=item_id, revision=2)])
        assert rejected.status == 'rejected'
        status = await tools.execute(project_id, turn, session, call_id, 'query', {
            'type': 'receipt.get', 'objectId': str(rejected.commandId),
        }, [], None, 'codex')
        assert status['status'] == 'rejected'
    else:
        with pytest.raises(ProjectError) as conflict:
            await tools.execute(project_id, turn, session, call_id, 'execute_command', {
                'type': 'asset.writeText', 'payload': {'name': 'notes.md', 'text': 'This write cannot prove a read'},
            }, [], None, 'codex')
        assert conflict.value.code == 'command_conflict'
        assert store.get_task(project_id, task_id) == task and not projects.snapshot(project_id).assets
    final = store.finalize_segment(project_id, turn, reply_text='', segment_status='complete')
    assert final['stage'] == 'status_unknown' and final['plan']['steps'][0]['status'] == 'pending'
    assert all(entry['status'] != 'verified' for entry in final['acceptedReceipts'])


@pytest.mark.anyio
async def test_plan_only_cannot_dispatch_after_saving(tmp_path, project):
    projects, project_id, session = project
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    turn = uuid4()
    store = business.decisions
    store.begin_task(project_id, uuid5(project_id, 'assistant'), turn, mode='auto', runtime='codex',
                     plan_only=True, referenced_asset_ids=[])
    gateway = ToolGateway(business, RunContext(
        runtime='codex', project_id=project_id, turn_id=turn, session=session, directory=tmp_path,
        config=None, messages=[], selected_skills=[], task_id=turn, task_stage='planning',
    ))
    try:
        saved = await gateway.call('plan-only', 'update_plan', {'summary': 'Draft a storyboard', 'planOnly': False})
        assert saved.error is None and saved.value['status'] == 'waiting_confirmation'
        assert saved.value['task']['planOnly'] is True
        refused = await gateway.call('attempt-write', 'execute_command', {
            'type': 'asset.writeText', 'payload': {'name': 'storyboard.md', 'text': 'Write without authorization'},
        })
        assert refused.error and refused.value['code'] == 'plan_confirmation_required'
        with pytest.raises(ProjectError) as confirmation:
            store.claim_plan_execution(project_id, session, turn, PlanConfirmInput(planRevision=1))
        assert confirmation.value.code == 'plan_confirmation_required'
        assert store.get_task(project_id, turn) == saved.value['task']
        assert not projects.snapshot(project_id).assets
    finally:
        await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('action', ['start', 'stop'])
async def test_local_model_control_requires_current_execution_turn(draft_plan, action):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    projects, tools, pid, task_id, session = draft_plan()
    directory, _ = projects._published_manifest(pid)
    engines = SimpleNamespace(control=AsyncMock(return_value={'status': 'queued'}), inventory=AsyncMock(return_value={}))
    tools.generation = SimpleNamespace(local_engines=engines)
    arguments = dict(action=action, recipeId='recipe', deploymentId='installed')

    async def call(turn, name='local_model_control'):
        gateway = ToolGateway(tools, RunContext(
            runtime='codex', project_id=pid, turn_id=turn, session=session, directory=directory,
            config=None, messages=[], selected_skills=[], mode='ask', task_stage='planning'))
        try:
            return await gateway.call('control', name, arguments if name == 'local_model_control' else {})
        finally:
            await gateway.close()

    assert not (await call(task_id, 'local_models')).error
    turn = claim_execution(tools.decisions, pid, task_id, session)
    assert (await call(task_id)).value.get('code') == 'plan_confirmation_required'
    engines.control.assert_not_awaited()
    assert (await call(turn)).value['status'] == 'queued'
    tools.decisions.finalize_segment(pid, turn, reply_text='Done', segment_status='complete')
    assert (await call(turn)).value.get('code') == 'plan_confirmation_required'
    engines.control.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize(('name', 'action', 'allowed'), [
    ('local_models', None, True),
    ('local_model_control', None, False),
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
@pytest.mark.parametrize('replayed_status', ['answer_saved', 'invalidated'])
async def test_prior_question_replay_does_not_pause_a_reopened_gateway(draft_plan, tmp_path, replayed_status):
    import sys
    from tempfile import TemporaryDirectory

    from opendirector.agent.cli_transport import turn_environment

    projects, business, project_id, task_id, session = draft_plan()
    store = business.decisions
    operation = uuid4()
    arguments = {'questions': SAMPLE_QUESTIONS}
    recorded = store.record_question(project_id, task_id, f'cli:{operation}', AskUserInput.model_validate(arguments))
    request_id = recorded['decision']['requestId']
    if replayed_status == 'answer_saved':
        store.submit_answer(project_id, session, request_id, DecisionAnswerSubmit.model_validate({
            'answers': [{'questionId': 'duration', 'source': 'custom', 'customText': '12 seconds'}],
        }))
    else:
        store.save_plan(project_id, task_id, UpdatePlanInput(summary='Replace question dependencies'))
        store.public_state(project_id, uuid5(project_id, 'assistant'))

    reopened = CreationProjects(LocalProjects(projects.local.repository))
    business = AgentTools(reopened, None, ModelConfigs(tmp_path))
    task = business.decisions.get_task(project_id, task_id)
    run = RunContext(runtime='codex', project_id=project_id, turn_id=task_id, session=session,
                     directory=reopened.root / 'Unified', config=None, messages=[], selected_skills=[],
                     mode='ask', task_id=task_id, task_stage=task['stage'])
    gateway = ToolGateway(business, run)
    events = asyncio.Queue()
    with TemporaryDirectory(prefix='od-plan-replay-') as temporary:
        work = Path(temporary)
        async with turn_environment(work, gateway, events, work) as env:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, '-m', 'opendirector.cli', '--operation-id', str(operation), 'ask-user', '--file', '-',
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                cwd=work, env=env,
            )
            stdout, stderr = await proc.communicate(json.dumps(arguments).encode())
            assert proc.returncode == 0, stderr.decode()
            replayed = json.loads(stdout)
            assert replayed['requestId'] == request_id
            assert replayed['decision']['status'] == replayed['status'] == replayed_status
            assert 'message' not in replayed
            assert not gateway.waiting_event.is_set()
            assert not (await gateway.call('read-after-replay', 'read_project', {})).error
    trace = []
    while not events.empty():
        trace.append(events.get_nowait())
    assert trace and all(event['type'] == 'tool' for event in trace)
    assert business.decisions.get_task(project_id, task_id) == task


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
        missing = await gateway.call(call_id, 'execute_command', publish_args)
        assert missing.error is not None and missing.retryable is True
        after_missing = store.get_task(project_id, task_id)
        assert after_missing['pendingWrites'] == []

        conflict = await gateway.call(call_id, 'execute_command', {
            'type': 'artifact.publish',
            'payload': {'name': 'other.txt', 'path': 'other.txt', 'expectedKind': 'text', 'sources': []},
        })
        assert '不同输入' in (conflict.error or '')

        restarted_store = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
        reconciled = restarted_store.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
        assert reconciled['stage'] == 'execution_failed' and reconciled['pendingWrites'] == []
        assert not projects.snapshot(project_id).assets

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


@pytest.mark.parametrize('read_tool', ['project', 'workshop'])
def test_plan_with_read_and_inspection_steps_reaches_completed_and_voice_step_replays(tmp_path, draft_plan, monkeypatch, read_tool):
    from unittest.mock import Mock
    from typer.testing import CliRunner
    from opendirector import cli
    from opendirector.application.library.voice_library import VoiceLibrary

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
    if read_tool == 'workshop':
        business.generation = Mock()
        business.generation.character_workshop.get.return_value.model_dump.return_value = {'revision': 1}
        assert run_cli('--operation-id', read_op, 'workshop', 'run', str(uuid4())) == {'revision': 1}
    else:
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
@pytest.mark.parametrize('kind', ['read', 'write'])
async def test_complete_step_only_accepts_inspection(draft_plan, kind):
    _, business, project_id, task_id, session = draft_plan(({'content': 'Verify output', 'kind': kind},))
    turn = claim_execution(business.decisions, project_id, task_id, session)
    task = business.decisions.get_task(project_id, task_id)
    call_id = f"cli:{task['plan']['steps'][0]['operationId']}"
    with pytest.raises(ProjectError) as refusal:
        await business.execute(project_id, turn, session, call_id, 'complete_step', {
            'stepId': 'step-1', 'summary': 'Done',
        }, [], None)
    assert (refusal.value.status, refusal.value.code) == (422, 'plan_step_kind_mismatch')
    assert business.decisions.get_task(project_id, task_id) == task


@pytest.mark.anyio
async def test_only_business_receipt_can_complete_write_step(draft_plan):
    projects, business, project_id, task_id, session = draft_plan()
    turn = claim_execution(business.decisions, project_id, task_id, session)
    task = business.decisions.get_task(project_id, task_id)
    call = f"cli:{task['plan']['steps'][0]['operationId']}"
    args = (project_id, turn, session, call)
    with pytest.raises(ProjectError) as conflict:
        await business.execute(*args, 'read_project', {}, [], None)
    assert conflict.value.code == 'command_conflict'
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
    step = store.get_task(project_id, task_id)['plan']['steps'][0]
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
        bad = await gateway.call(call_id, 'execute_command', {'type': 'canvas.createGeneration', 'payload': {}})
        assert bad.error is not None and bad.release_id is True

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


@pytest.mark.anyio
async def test_workshop_respects_ask_steps_and_forwards_model(draft_plan, tmp_path):
    from unittest.mock import AsyncMock, Mock

    _, tools, pid, tid, session = draft_plan(({'content': 'Inspect', 'kind': 'read'}, 'Generate'))
    store = tools.decisions
    workshop = Mock()
    workshop.get.return_value.model_dump.return_value = {'revision': 1}
    workshop.action = AsyncMock(return_value=workshop.get.return_value)
    tools.generation = Mock(character_workshop=workshop)
    read = {'editorId': str(uuid4())}
    request = {'action': 'generate', 'segmentId': str(uuid4()), 'revision': 1, 'operationId': str(uuid4())}
    write = {**read, 'request': request}

    def gateway(turn, stage):
        return ToolGateway(tools, RunContext(
            runtime='codex', runtime_model='selected', thinking='high', project_id=pid, turn_id=turn,
            session=session, directory=tmp_path, config=None, messages=[], selected_skills=[],
            mode='ask', task_id=tid, task_stage=stage,
        ))

    planning = gateway(tid, 'waiting_confirmation')
    try:
        assert (await planning.call('read', 'workshop', read)).value == {'revision': 1}
        blocked = await planning.call('write', 'workshop', write)
        assert blocked.error and blocked.value['code'] == 'plan_confirmation_required'
        workshop.action.assert_not_awaited()
    finally:
        await planning.close()

    turn = claim_execution(store, pid, tid, session)
    first, second = store.get_task(pid, tid)['plan']['steps']
    execution = gateway(turn, 'executing')
    try:
        read_id = f"cli:{first['operationId']}"
        write_id = f"cli:{second['operationId']}"
        for call_id, payload in (
            (read_id, write), (write_id, write),
            ('nested', {**read, 'request': {**request, 'operationId': second['operationId']}}),
        ):
            refused = await execution.call(call_id, 'workshop', payload)
            assert refused.error and refused.value['code'] == 'command_conflict'
        assert (await execution.call(f'cli:{uuid4()}', 'workshop', write)).error is None
        workshop.action.assert_awaited_once()
        sent = workshop.action.await_args.args[2]
        assert sent['operationId'] == request['operationId']
        assert sent['assistantModel']['runtimeModel'] == 'selected' and sent['assistantModel']['thinking'] == 'high'
        await tools.execute(pid, turn, session, read_id, 'workshop', read, [], None)
        task = store.get_task(pid, tid)
        assert [step['status'] for step in task['plan']['steps']] == ['completed', 'pending']
        store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1))
        with pytest.raises(ProjectError) as stale:
            await tools.execute(pid, turn, session, 'stale', 'workshop', write, [], None)
        assert stale.value.code == 'plan_confirmation_required'
        workshop.action.assert_awaited_once()
    finally:
        await execution.close()

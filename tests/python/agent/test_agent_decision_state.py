"""Decision-state contracts using real project storage, without API or runtime tools."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
from uuid import UUID, uuid4, uuid5

import pytest
from filelock import Timeout
from pydantic import ValidationError

from opendirector.agent.conversations import ConversationIndex
from opendirector.agent.decisions import (
    AnswerItemInput, AskUserInput, CompleteStepInput, DecisionAnswerSubmit, DecisionStore,
    PlanAdjustInput, PlanConfirmInput, PlanDraftInput, QuestionItemModel,
    UpdatePlanInput, build_continuation_prompt_block, build_execution_prompt_block,
    capture_related_versions, extract_plan_steps, normalize_answers,
    related_versions_valid, strip_recommended_marker,
)
from opendirector.application.creation.creation_history import CreationHistory
from opendirector.domain.agent_runtime import ASK_SUPPORTED_RUNTIMES
from opendirector.domain.creation.base import agent_command_id
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects, durable_json
from opendirector.infrastructure.local_projects import LocalProjects

pytestmark = pytest.mark.cpu

SAMPLE_QUESTION = {
    'id': 'duration', 'question': '视频成片的目标时长是多少？',
    'options': [
        {'id': '8s', 'label': '8 秒（推荐）', 'impact': '标准节奏'},
        {'id': '5s', 'label': '5 秒', 'impact': '快节奏'},
        {'id': '15s', 'label': '15 秒', 'impact': '舒缓叙事'},
    ],
}
CUSTOM_SUBMISSION = DecisionAnswerSubmit(answers=[
    AnswerItemInput(questionId='duration', source='custom', customText='12 秒，最后留 3 秒空镜'),
])


@pytest.fixture
def project(tmp_path):
    projects = CreationProjects(LocalProjects(tmp_path))
    pid, session = uuid4(), str(uuid4())
    receipt = projects.execute(parse_command({
        'type': 'project.create', 'commandId': uuid4(), 'projectId': pid,
        'payload': {'name': 'Decision state'},
    }))
    assert receipt.status == 'applied'
    projects.open(pid, session)
    return projects, pid, session


@pytest.fixture
def task(project):
    projects, pid, _ = project
    store = DecisionStore(projects)
    tid = uuid4()
    store.begin_task(pid, uuid5(pid, 'assistant'), tid, mode='ask', runtime='default', referenced_asset_ids=[])
    return store, tid


def test_command_id_for_write_preserves_stored_cli_identity_and_uses_operation_uuid(project, task):
    projects, pid, session = project
    store, tid = task
    turn = tid
    accepted_op, pending_op, new_op = uuid4(), uuid4(), uuid4()
    accepted_call, pending_call = f'cli:{accepted_op}', f'cli:{pending_op}'
    accepted_id, pending_id = agent_command_id(turn, accepted_call), agent_command_id(turn, pending_call)
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current['acceptedReceipts'] = [{
            'commandId': str(accepted_id), 'callId': accepted_call, 'turnId': str(turn),
            'type': 'asset.writeText', 'status': 'applied', 'receipt': {},
        }]
        current['pendingWrites'] = [{
            'commandId': str(pending_id), 'callId': pending_call, 'turnId': str(turn),
            'type': 'asset.writeText', 'inputFingerprint': 'f', 'command': {}, 'dispatchState': 'reserved',
        }]
        store._write_raw(directory, data)
    assert store.command_id_for_write(pid, turn, accepted_call) == accepted_id
    assert store.command_id_for_write(pid, turn, pending_call) == pending_id
    assert store.command_id_for_write(pid, turn, f'cli:{new_op}') == new_op
    assert store.command_id_for_write(pid, turn, 'call-1') == agent_command_id(turn, 'call-1')
    malformed = 'cli:not-a-uuid'
    assert store.command_id_for_write(pid, turn, malformed) == agent_command_id(turn, malformed)


def _write_text_asset(projects, pid, session, name):
    receipt = projects.execute(parse_command({
        'type': 'asset.writeText', 'commandId': uuid4(), 'projectId': pid,
        'payload': {'name': name, 'text': 'Original brief'},
    }), session=session)
    assert receipt.status == 'applied'
    return projects.snapshot(pid).assets[-1]


def _delete_asset(projects, pid, session, asset):
    preview = CreationHistory(projects).delete_preview(pid, [asset.id], clear_history=False)
    receipt = projects.execute(parse_command({
        'type': 'asset.delete', 'commandId': uuid4(), 'projectId': pid,
        'payload': {'assetIds': [asset.id], 'clearHistory': False},
        'expectedVersions': [{'objectType': 'asset', 'id': asset.id, 'revision': asset.revision}],
        'expectedPreview': preview['fingerprint'],
    }), session=session)
    assert receipt.status == 'applied'
    assert asset.id not in {item.id for item in projects.snapshot(pid).assets}


def _record_completed_plan_write(project, store, task_id, turn_id, *, stage):
    projects, pid, session = project
    operation_id = str(uuid5(task_id, 'plan:1:step-1'))
    call_id = f'cli:{operation_id}'
    command_id = UUID(call_id.removeprefix('cli:'))
    receipt = projects.execute(parse_command({
        'type': 'asset.writeText', 'commandId': command_id, 'projectId': pid,
        'payload': {'name': 'storyboard.md', 'text': 'Saved storyboard'},
    }), session=session, source='agent')
    assert receipt.status == 'applied'
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(task_id)]
        if stage == 'executing':
            current.update(stage=stage, confirmedPlanRevision=1, executionContinuationId=str(turn_id))
            current['segmentTurnIds'].append(str(turn_id))
        current['plan']['steps'][0]['status'] = 'completed'
        current['acceptedReceipts'].append({
            'commandId': str(command_id), 'callId': call_id, 'type': 'asset.writeText',
            'turnId': str(turn_id), 'status': receipt.status, 'receipt': receipt.model_dump(mode='json'),
        })
        store._write_raw(directory, data)
    return operation_id, command_id, receipt


@pytest.mark.parametrize('decision_status', ['answer_saved', 'resume_failed', 'resuming'])
def test_answered_plan_accepts_current_explicit_step_selection(project, task, tmp_path, decision_status):
    _, pid, session = project
    store, tid = task
    store.save_plan(pid, tid, UpdatePlanInput(summary='Video plan', steps=['Write storyboard', 'Edit video']))
    execute_turn = uuid5(tid, 'execute:1')
    op_id, command_id, receipt = _record_completed_plan_write(project, store, tid, execute_turn, stage='executing')
    question = store.record_question(pid, execute_turn, 'duration', AskUserInput(questions=[SAMPLE_QUESTION]))['decision']
    request_id = question['requestId']
    answer = store.submit_answer(pid, session, request_id, CUSTOM_SUBMISSION)
    continuation = UUID(answer['continuationId'])
    with store._open_store(pid) as (_, directory, _, data):
        data['decisions'][request_id]['status'] = decision_status
        current = data['tasks'][str(tid)]
        if decision_status == 'resuming':
            current.update(stage='resuming', pendingModelTurnId=str(continuation))
        store._write_raw(directory, data)
    draft = UpdatePlanInput(summary='12-second video', steps=['Write storyboard', 'Edit 12-second video'])
    if decision_status == 'resuming':
        with pytest.raises(ProjectError) as rejected:
            store.save_plan(pid, continuation, draft)
        assert rejected.value.code == 'plan_step_reexecution_required'
    with pytest.raises(ProjectError) as unselected:
        store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=2, prompt=draft.summary, steps=draft.steps))
    assert unselected.value.code == 'plan_confirmation_required'

    updated = store.adjust_plan(pid, session, tid, PlanAdjustInput(
        planRevision=2, expectedTurnId=continuation, prompt=draft.summary, steps=draft.steps, retainStepIds=['step-1'],
    ))
    assert updated['stage'] == 'waiting_confirmation'
    assert updated['confirmedPlanRevision'] is None
    assert updated['plan']['revision'] == 3
    assert updated['plan']['updatedAtTurnId'] == str(continuation)
    assert updated['plan']['steps'][0]['operationId'] == op_id
    assert updated['plan']['steps'][0]['status'] == 'completed'
    assert updated['activeDecisionId'] is None and updated['pendingContinuationId'] is None
    assert 'pendingModelTurnId' not in updated
    reopened_projects = CreationProjects(LocalProjects(tmp_path))
    reopened = DecisionStore(reopened_projects)
    assert reopened.get_task(pid, tid) == updated
    replay = reopened.submit_answer(pid, session, request_id, CUSTOM_SUBMISSION)
    assert replay['replayed'] and replay['status'] == 'completed'
    assert replay['decision']['answers'] == answer['decision']['answers']
    assert reopened_projects.receipt(pid, command_id) == receipt
    with pytest.raises(ProjectError) as consumed:
        reopened.adjust_plan(pid, session, tid, PlanAdjustInput(
            planRevision=3, expectedTurnId=continuation, retainStepIds=['step-1'],
        ))
    assert consumed.value.code == 'plan_revision_stale'
    for old_turn in (execute_turn, continuation):
        with pytest.raises(ProjectError) as stale:
            reopened.save_plan(pid, old_turn, draft)
        assert stale.value.code == 'plan_revision_stale'


def test_answered_plan_selection_rejects_stale_asset_dependency(project):
    projects, pid, session = project
    asset = _write_text_asset(projects, pid, session, 'brief.md')
    store, tid = DecisionStore(projects), uuid4()
    store.begin_task(pid, uuid5(pid, 'assistant'), tid, mode='ask', runtime='default', referenced_asset_ids=[str(asset.id)])
    question = store.record_question(pid, tid, 'duration', AskUserInput(
        questions=[SAMPLE_QUESTION], plan='- Edit from brief',
    ))['decision']
    answer = store.submit_answer(pid, session, question['requestId'], CUSTOM_SUBMISSION)
    _delete_asset(projects, pid, session, asset)
    with pytest.raises(ProjectError) as stale:
        store.adjust_plan(pid, session, tid, PlanAdjustInput(
            planRevision=1, expectedTurnId=answer['continuationId'], prompt='- Edit video', retainStepIds=[],
        ))
    assert stale.value.code == 'decision_version_invalidated'
    assert store.get_task(pid, tid) == answer['task']


def test_adjustment_cannot_resolve_a_later_answer_on_the_same_plan_revision(project, task):
    _, pid, session = project
    store, tid = task
    store.save_plan(pid, tid, UpdatePlanInput(summary='Original plan'))
    old_adjustment = PlanAdjustInput(planRevision=1, prompt='Unrelated adjustment', retainStepIds=[])
    question = store.record_question(pid, tid, 'duration', AskUserInput(questions=[SAMPLE_QUESTION]))['decision']
    answer = store.submit_answer(pid, session, question['requestId'], CUSTOM_SUBMISSION)
    assert answer['task']['planRevision'] == 1

    for payload in (old_adjustment, old_adjustment.model_copy(update={'expectedTurnId': tid})):
        with pytest.raises(ProjectError) as stale:
            store.adjust_plan(pid, session, tid, payload)
        assert stale.value.code == 'plan_revision_stale'
        assert store.get_task(pid, tid) == answer['task']


def test_running_auto_appends_with_original_write_and_resolves_ambiguous_edits(project, tmp_path):
    projects, pid, session = project
    store, tid = DecisionStore(projects), uuid4()
    store.begin_task(pid, uuid5(pid, 'assistant'), tid, mode='auto', runtime='default', referenced_asset_ids=[])
    store.save_plan(pid, tid, UpdatePlanInput(summary='Video plan', steps=['Write storyboard', 'Edit video']))
    op_id, command_id, receipt = _record_completed_plan_write(project, store, tid, tid, stage='running')

    extended = store.save_plan(pid, tid, UpdatePlanInput(
        summary='Video plan', steps=['Write storyboard', 'Edit video', 'Review result'],
    ))['task']
    assert extended['stage'] == 'running' and extended['confirmedPlanRevision'] is None
    assert extended['planRevision'] == 2
    assert extended['plan']['steps'][0]['status'] == 'completed'
    assert extended['plan']['steps'][0]['operationId'] == op_id
    assert extended['plan']['steps'][2]['status'] == 'pending'
    reopened_projects = CreationProjects(LocalProjects(tmp_path))
    reopened = DecisionStore(reopened_projects)
    assert reopened.get_task(pid, tid) == extended
    assert reopened_projects.receipt(pid, command_id) == receipt

    reordered_steps = ['Edit video', 'Write storyboard', 'Review result']
    for changed in (
        UpdatePlanInput(summary='Video plan', steps=reordered_steps),
        UpdatePlanInput(summary='New constraints', steps=['Write storyboard', 'Edit video', 'Review result', 'Publish']),
        UpdatePlanInput(summary='Video plan', steps=['Write storyboard', 'Edit video', 'Review result', 'Write storyboard']),
    ):
        with pytest.raises(ProjectError) as rejected:
            reopened.save_plan(pid, tid, changed)
        assert rejected.value.code == 'plan_step_reexecution_required'
        assert reopened.get_task(pid, tid) == extended

    adjusted = reopened.adjust_plan(pid, session, tid, PlanAdjustInput(
        planRevision=2, steps=reordered_steps, retainStepIds=['step-1'],
    ))
    assert adjusted['stage'] == 'running' and adjusted['confirmedPlanRevision'] is None
    assert adjusted['planRevision'] == 3
    assert adjusted['plan']['steps'][1]['operationId'] == op_id
    with pytest.raises(ProjectError) as stale:
        reopened.save_plan(pid, tid, UpdatePlanInput(summary='Video plan', steps=['Write storyboard', 'Edit video']))
    assert stale.value.code == 'plan_revision_stale'
    assert reopened.get_task(pid, tid) == adjusted

    continued = reopened.save_plan(pid, tid, UpdatePlanInput(
        summary='Video plan', steps=[*reordered_steps, 'Publish video'],
    ))['task']
    assert continued['stage'] == 'running' and continued['planRevision'] == 4
    assert continued['plan']['steps'][1]['operationId'] == op_id


@pytest.mark.parametrize('suffix', ['(Recommended)', '(recommended)', '（推荐）', '(推荐)', '[Recommended]', '【推荐】'])
def test_option_labels_strip_recommendation_badges(suffix):
    question = deepcopy(SAMPLE_QUESTION)
    question['options'][0]['label'] = f'8 秒 {suffix} {suffix}'
    parsed = AskUserInput(questions=[question])
    assert parsed.questions[0].options[0].label == '8 秒'
    assert strip_recommended_marker('  First option  ') == 'First option'
    assert strip_recommended_marker('Keep (Recommended) in the middle') == 'Keep (Recommended) in the middle'


@pytest.mark.parametrize('change', [
    {'options': []},
    {'options': [SAMPLE_QUESTION['options'][0]] * 2},
    {'options': [{'id': 'a', 'label': ' ', 'impact': 'Impact'}]},
    {'options': [{'id': 'a', 'label': '(Recommended)', 'impact': 'Impact'}]},
    {'options': [{'id': ' ', 'label': 'Label', 'impact': 'Impact'}]},
    {'options': [{'id': 'a', 'label': 'Label', 'impact': ' '}]},
    {'id': ' '}, {'question': ' '}, {'unexpected': True},
    {'defaultOptionIds': ['8s']}, {'defaultText': 'default'},
    {'required': False, 'defaultOptionIds': ['missing']},
    {'required': False, 'defaultOptionIds': ['8s', '5s']},
    {'required': False, 'defaultText': ' '},
    {'required': False, 'defaultOptionIds': ['8s'], 'defaultText': 'conflict'},
    {'required': False, 'multiSelect': True, 'defaultOptionIds': ['8s', '8s']},
])
def test_question_option_and_default_validation(change):
    with pytest.raises(ValidationError):
        QuestionItemModel.model_validate({**deepcopy(SAMPLE_QUESTION), **change})


def test_question_group_requires_unique_ids_and_bounded_count():
    for questions in ([], [SAMPLE_QUESTION, SAMPLE_QUESTION], [dict(SAMPLE_QUESTION, id=str(i)) for i in range(5)]):
        with pytest.raises(ValidationError):
            AskUserInput(questions=questions)


@pytest.mark.parametrize(('multi_select', 'source', 'fields', 'selected', 'text'), [
    (False, 'options', {'selectedOptionIds': ['8s']}, ['8s'], '8 秒'),
    (True, 'options', {'selectedOptionIds': ['15s', '5s', '15s']}, ['15s', '5s'], '15 秒、5 秒'),
    (False, 'custom', {'customText': '  12 秒，最后留 3 秒空镜  '}, [], '12 秒，最后留 3 秒空镜'),
])
def test_answers_normalize_single_multi_and_custom(multi_select, source, fields, selected, text):
    question = QuestionItemModel(**dict(SAMPLE_QUESTION, multiSelect=multi_select)).model_dump()
    answer = AnswerItemInput(questionId='duration', source=source, **fields)
    normalized, fingerprint = normalize_answers([question], [answer])
    assert normalized[0]['source'] == source
    assert normalized[0]['selectedOptionIds'] == selected
    assert normalized[0]['displayText'] == text
    assert fingerprint.startswith('sha256:')
    assert normalize_answers([question], [answer]) == (normalized, fingerprint)


@pytest.mark.parametrize('answer', [
    {'questionId': 'missing', 'source': 'custom', 'customText': 'answer'},
    {'questionId': 'duration', 'source': 'custom', 'customText': ' '},
    {'questionId': 'duration', 'source': 'custom', 'customText': '12s', 'selectedOptionIds': ['8s']},
    {'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['8s'], 'customText': '12s'},
    {'questionId': 'duration', 'source': 'options'},
    {'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['8s', '5s']},
    {'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['missing']},
    {'questionId': 'duration', 'source': 'default'},
])
def test_invalid_answer_is_rejected(answer):
    question = QuestionItemModel(**SAMPLE_QUESTION).model_dump()
    with pytest.raises(ProjectError) as caught:
        normalize_answers([question], [AnswerItemInput(**answer)])
    assert (caught.value.status, caught.value.code) == (422, 'decision_answer_invalid')


@pytest.mark.parametrize('defaults', [
    {'defaultOptionIds': ['8s']}, {'defaultText': 'Use 12 seconds'},
    {'multiSelect': True, 'defaultOptionIds': ['8s', '5s']},
])
def test_optional_answers_use_explicit_defaults_and_question_order(defaults):
    required = QuestionItemModel(**SAMPLE_QUESTION).model_dump()
    optional = QuestionItemModel(**dict(SAMPLE_QUESTION, id='optional', required=False, **defaults)).model_dump()
    answer = CUSTOM_SUBMISSION.answers[0]
    omitted = normalize_answers([optional, required], [answer])
    explicit = normalize_answers([optional, required], [answer, AnswerItemInput(questionId='optional', source='default')])
    assert omitted == explicit
    assert [a['questionId'] for a in omitted[0]] == ['optional', 'duration']
    assert omitted[0][0]['source'] == 'default'
    assert omitted[0][0]['selectedOptionIds'] == defaults.get('defaultOptionIds', [])
    assert omitted[0][0]['customText'] == defaults.get('defaultText')


@pytest.mark.parametrize('fields', [{'selectedOptionIds': ['5s']}, {'customText': '12s'}])
def test_default_source_cannot_silently_discard_an_explicit_answer(fields):
    question = QuestionItemModel(**dict(SAMPLE_QUESTION, required=False, defaultOptionIds=['8s'])).model_dump()
    with pytest.raises(ProjectError, match='默认值'):
        normalize_answers([question], [AnswerItemInput(questionId='duration', source='default', **fields)])


def test_missing_required_duplicate_and_missing_default_answers_are_rejected():
    question = QuestionItemModel(**SAMPLE_QUESTION).model_dump()
    for answers in ([], [CUSTOM_SUBMISSION.answers[0]] * 2):
        with pytest.raises(ProjectError) as caught:
            normalize_answers([question], answers)
        assert caught.value.code == 'decision_answer_invalid'
    question['required'] = False
    with pytest.raises(ProjectError):
        normalize_answers([question], [AnswerItemInput(questionId='duration', source='default')])


def test_plan_models_and_step_extraction():
    assert extract_plan_steps('Plan\n1. Inspect assets\n- Write storyboard\n[opendirector-replies]: #') == [
        'Inspect assets', 'Write storyboard',
    ]
    assert extract_plan_steps('A short plan') == ['A short plan']
    assert len(extract_plan_steps('\n'.join(f'- Step {i}' for i in range(30)))) == 20
    for model, payload in ((PlanConfirmInput, {'planRevision': 0}), (PlanDraftInput, {'summary': ' '}),
                           (UpdatePlanInput, {'summary': 'Plan', 'steps': [{'content': ' ', 'kind': 'read'}]})):
        with pytest.raises(ValidationError):
            model.model_validate(payload)


@pytest.mark.parametrize(('model', 'payload'), [
    (UpdatePlanInput, {'summary': 'Plan', 'steps': ['   ']}),
    (PlanDraftInput, {'summary': 'Plan', 'steps': ['   ']}),
    (AskUserInput, {'questions': [SAMPLE_QUESTION], 'plan': '   '}),
    (AskUserInput, {'questions': [SAMPLE_QUESTION], 'stage': '   '}),
    (AskUserInput, {'questions': [SAMPLE_QUESTION], 'plan': {'summary': 'Plan', 'steps': ['   ']}}),
    (CompleteStepInput, {'stepId': '  ', 'summary': 'ok'}),
    (CompleteStepInput, {'stepId': 'step-1', 'summary': '  '}),
])
def test_plan_and_question_string_branches_reject_blank_values(model, payload):
    with pytest.raises(ValidationError, match='Field must not be blank'):
        model.model_validate(payload)


def test_plan_and_question_string_branches_trim_valid_values():
    assert UpdatePlanInput(summary='Plan', steps=['  Write  ']).steps == ['Write']
    assert PlanDraftInput(summary='Plan', steps=['  Inspect  ']).steps == ['Inspect']
    question = AskUserInput(questions=[SAMPLE_QUESTION], stage=' planning ', plan=' Draft ')
    assert (question.stage, question.plan) == ('planning', 'Draft')
    assert CompleteStepInput(stepId=' step-1 ', summary=' Verified ').model_dump() == {
        'stepId': 'step-1', 'summary': 'Verified',
    }


@pytest.mark.parametrize('runtime', sorted(ASK_SUPPORTED_RUNTIMES))
def test_supported_runtimes_including_pi_accept_ask(project, runtime):
    projects, pid, _ = project
    task = DecisionStore(projects).begin_task(
        pid, uuid5(pid, 'assistant'), uuid4(), mode='ask', runtime=runtime, referenced_asset_ids=[],
    )
    assert (task['mode'], task['stage'], task['runtime']) == ('ask', 'planning', runtime)


def test_unsupported_runtime_cannot_create_an_ask_task(project):
    projects, pid, _ = project
    store = DecisionStore(projects)
    with pytest.raises(ProjectError) as caught:
        store.begin_task(pid, uuid5(pid, 'assistant'), uuid4(), mode='ask', runtime='jiuwenswarm', referenced_asset_ids=[])
    assert caught.value.code == 'ask_mode_runtime_unsupported'
    assert store.public_state(pid, uuid5(pid, 'assistant')) == {'tasks': [], 'decisions': []}
    auto = store.begin_task(pid, uuid5(pid, 'assistant'), uuid4(), mode='auto', runtime='jiuwenswarm', referenced_asset_ids=[])
    assert auto['stage'] == 'running'


@pytest.mark.parametrize('runtime', ['pi', 'jiuwenswarm'])
def test_lazy_task_uses_only_a_matching_current_user_turn_and_checks_runtime(project, runtime):
    projects, pid, _ = project
    store, tid = DecisionStore(projects), uuid4()
    with store._open_store(pid) as (_, directory, _, _):
        (directory / 'agent-runs').mkdir(exist_ok=True)
        durable_json(directory / 'agent-runs' / 'conversation.json', {
            'conversationId': str(uuid5(pid, 'assistant')), 'runtime': runtime,
            'messages': [{'role': 'user', 'id': str(tid), 'mode': 'ask'}],
        })
    with pytest.raises(ProjectError) as caught:
        store.save_plan(pid, uuid4(), UpdatePlanInput(summary='Unknown turn'))
    assert caught.value.code == 'missing_object'
    if runtime == 'jiuwenswarm':
        with pytest.raises(ProjectError) as caught:
            store.save_plan(pid, tid, UpdatePlanInput(summary='Plan'))
        assert caught.value.code == 'ask_mode_runtime_unsupported'
        assert store.get_task(pid, tid) is None
    else:
        saved = store.save_plan(pid, tid, UpdatePlanInput(summary='Plan'))
        assert saved['task']['taskId'] == str(tid)
        assert saved['task']['runtime'] == runtime


def test_answer_replay_conflict_and_reopen_preserve_draft(project, task, tmp_path):
    projects, pid, session = project
    store, tid = task
    with store._open_store(pid) as (_, directory, _, _):
        conversation_file = directory / 'agent-runs' / 'conversation.json'
        conversation = {'conversationId': str(uuid5(pid, 'assistant')), 'draft': 'Unsent draft', 'skills': ['storyboard'], 'messages': []}
        durable_json(conversation_file, conversation)
    recorded = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))
    assert store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION])) == recorded
    decision = recorded['decision']
    assert decision['taskId'] == str(tid)
    assert decision['messageId'] == str(uuid5(tid, 'assistant'))
    saved = store.submit_answer(pid, session, decision['requestId'], CUSTOM_SUBMISSION)
    assert saved['replayed'] is False
    assert saved['status'] == saved['task']['stage'] == 'answer_saved'
    assert saved['continuationId'] == str(uuid5(UUID(decision['requestId']), 'continuation'))
    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    replayed = reopened.submit_answer(pid, session, decision['requestId'], CUSTOM_SUBMISSION)
    assert replayed == {**saved, 'replayed': True}
    assert reopened.task_for_turn(pid, saved['continuationId'])['taskId'] == str(tid)
    with pytest.raises(ProjectError) as caught:
        reopened.submit_answer(pid, session, decision['requestId'], DecisionAnswerSubmit(answers=[
            AnswerItemInput(questionId='duration', source='options', selectedOptionIds=['15s']),
        ]))
    assert caught.value.code == 'decision_answer_conflict'
    assert json.loads(conversation_file.read_text()) == conversation
    assert reopened.public_state(pid, uuid5(pid, 'assistant'))['decisions'][0]['answers'] == saved['decision']['answers']


def test_project_task_question_identity_isolation(project, task):
    projects, pid, session = project
    store, tid = task
    decision = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))['decision']
    other_pid = uuid4()
    assert projects.execute(parse_command({
        'type': 'project.create', 'commandId': uuid4(), 'projectId': other_pid, 'payload': {'name': 'Other'},
    })).status == 'applied'
    other_session = str(uuid4())
    projects.open(other_pid, other_session)
    assert store.get_task(other_pid, tid) is None
    assert store.task_for_turn(other_pid, tid) is None
    assert store.public_state(other_pid, uuid5(other_pid, 'assistant')) == {'tasks': [], 'decisions': []}
    for target, target_session, request_id in ((other_pid, other_session, decision['requestId']), (pid, session, uuid4())):
        with pytest.raises(ProjectError) as caught:
            store.submit_answer(target, target_session, request_id, CUSTOM_SUBMISSION)
        assert caught.value.code == 'missing_object'
    with pytest.raises(ProjectError) as caught:
        store.save_plan(other_pid, tid, UpdatePlanInput(summary='Wrong project'))
    assert caught.value.code == 'missing_object'
    with pytest.raises(ProjectError) as caught:
        store.record_question(pid, tid, 'second-question', AskUserInput(questions=[SAMPLE_QUESTION]))
    assert caught.value.code == 'task_waiting_input'
    assert store.get_task(pid, tid)['activeDecisionId'] == decision['requestId']


def test_question_request_replay_checks_original_input_after_reopen(project, task, tmp_path):
    _, pid, _ = project
    store, tid = task
    request = AskUserInput(questions=[SAMPLE_QUESTION], plan='Original draft')
    recorded = store.record_question(pid, tid, 'question', request)
    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    assert reopened.record_question(pid, tid, 'question', request) == recorded

    changed = AskUserInput(questions=[SAMPLE_QUESTION], plan='Different draft')
    with pytest.raises(ProjectError) as caught:
        reopened.record_question(pid, tid, 'question', changed)
    assert caught.value.status == 409
    assert caught.value.code == 'command_conflict'
    assert reopened.get_task(pid, tid)['plan'] == recorded['task']['plan']


def test_task_for_turn_returns_none_for_missing_project_or_store(project):
    projects, pid, _ = project
    store = DecisionStore(projects)
    assert store.task_for_turn(uuid4(), uuid4()) is None
    assert store.task_for_turn(pid, uuid4()) is None


@pytest.mark.parametrize('failure', ['blocked', 'symlink'])
def test_task_for_turn_rejects_storage_integrity_errors(project, task, tmp_path, failure):
    projects, pid, _ = project
    store, tid = task
    if failure == 'blocked':
        projects._journal(pid).write_text('{}')
        with projects.local.transaction():
            projects._recover()
        assert projects._blocked[str(pid)]
    else:
        with store._open_store(pid) as (_, directory, _, _):
            file = store._file(directory)
        target = tmp_path / 'external-decisions.json'
        file.rename(target)
        file.symlink_to(target)
    with pytest.raises(ProjectError) as caught:
        store.task_for_turn(pid, tid)
    assert caught.value.status == 409
    if failure == 'blocked':
        assert caught.value.code == 'storage_unavailable'
    else:
        assert file.is_symlink() and target.is_file()


def test_task_for_turn_propagates_other_project_errors(project, monkeypatch):
    projects, pid, _ = project
    error = ProjectError('Injected storage failure', 500)

    def fail_find(*args):
        raise error

    monkeypatch.setattr(projects, '_find', fail_find)
    with pytest.raises(ProjectError) as caught:
        DecisionStore(projects).task_for_turn(pid, uuid4())
    assert caught.value is error


def test_store_uses_head_only_snapshots_only_when_needed(project, monkeypatch):
    projects, pid, session = project
    store, tid, cid = DecisionStore(projects), uuid4(), uuid5(pid, 'assistant')

    def fail_load(*args):
        pytest.fail('Decision state must not replay project history')

    def fail_current(*args):
        pytest.fail('This operation does not need a project snapshot')

    monkeypatch.setattr(projects, '_load', fail_load)
    with monkeypatch.context() as patch:
        patch.setattr(projects, '_current', fail_current)
        assert store.get_task(pid, tid) is None
        assert store.task_for_turn(pid, tid) is None
        assert store.public_state(pid, cid) == {'tasks': [], 'decisions': []}
        store.begin_task(pid, cid, tid, mode='ask', runtime='default', referenced_asset_ids=[])
        store.save_plan(pid, tid, UpdatePlanInput(summary='Plan'))
        adjusted = store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1, prompt='Revised plan'))
        assert store.get_task(pid, tid) == store.task_for_turn(pid, tid) == adjusted
        assert store.public_state(pid, cid) == {'tasks': [adjusted], 'decisions': []}
    new_turn = uuid4()
    store.begin_task(pid, cid, new_turn, mode='ask', runtime='default', referenced_asset_ids=[], continue_existing=True)
    recorded = store.record_question(pid, new_turn, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))
    assert store.public_state(pid, cid)['decisions'] == [recorded['decision']]
    with monkeypatch.context() as patch:
        patch.setattr(projects, '_current', fail_current)
        assert store.public_state(pid, uuid4()) == {'tasks': [], 'decisions': []}
        assert store.get_task(pid, tid) == store.task_for_turn(pid, tid) == recorded['task']
    saved = store.submit_answer(pid, session, recorded['decision']['requestId'], CUSTOM_SUBMISSION)
    assert store.task_for_turn(pid, saved['continuationId']) == saved['task']
    assert store.public_state(pid, cid)['decisions'] == [saved['decision']]


@pytest.mark.parametrize('status', ['completed', 'invalidated', 'resuming', 'status_unknown'])
def test_public_state_skips_snapshot_for_inactive_decisions(project, task, monkeypatch, status):
    projects, pid, _ = project
    store, tid = task
    decision = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))['decision']
    with store._open_store(pid) as (_, directory, _, data):
        data['decisions'][decision['requestId']]['status'] = status
        store._write_raw(directory, data)

    def fail_current(*args):
        pytest.fail('Inactive decisions do not need a project snapshot')

    monkeypatch.setattr(projects, '_current', fail_current)
    assert store.public_state(pid, uuid5(pid, 'assistant'))['decisions'][0]['status'] == status


@pytest.mark.parametrize('answer_saved', [False, True])
def test_reopen_repairs_task_links_for_already_invalidated_question(project, task, tmp_path, monkeypatch, answer_saved):
    _, pid, session = project
    store, tid = task
    decision = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))['decision']
    request_id = decision['requestId']
    if answer_saved:
        decision = store.submit_answer(pid, session, request_id, CUSTOM_SUBMISSION)['decision']
    with store._open_store(pid) as (_, directory, _, data):
        data['decisions'][request_id]['status'] = 'invalidated'
        data['tasks'][str(tid)]['activeDecisionId'] = None
        store._write_raw(directory, data)

    def fail_current(*args):
        pytest.fail('Repairing links to an invalidated question does not require a snapshot')

    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    monkeypatch.setattr(reopened.projects, '_current', fail_current)
    state = reopened.public_state(pid, uuid5(pid, 'assistant'))
    assert state['decisions'] == [{**decision, 'status': 'invalidated'}]
    current_task = state['tasks'][0]
    assert current_task['stage'] == 'interrupted'
    assert current_task['activeDecisionId'] is None
    assert current_task['pendingContinuationId'] is None
    assert reopened.get_task(pid, tid) == current_task


@pytest.mark.parametrize(('status', 'asset_changed'), [
    ('absent', False), ('task', False), ('waiting_input', False),
    ('waiting_input', True), ('answer_saved', True), ('resume_failed', True),
])
def test_decision_reads_remain_available_during_canvas_publication(project, monkeypatch, status, asset_changed):
    projects, pid, session = project
    store, tid, cid = DecisionStore(projects), uuid4(), uuid5(pid, 'assistant')
    assert projects.execute(parse_command({
        'type': 'asset.writeText', 'commandId': uuid4(), 'projectId': pid,
        'payload': {'name': 'brief.md', 'text': 'Original brief'},
    }), session=session).status == 'applied'
    asset = projects.snapshot(pid).assets[-1]
    if status != 'absent':
        store.begin_task(pid, cid, tid, mode='ask', runtime='default', referenced_asset_ids=[str(asset.id)])
    if status not in {'absent', 'task'}:
        decision = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))['decision']
        if status in {'answer_saved', 'resume_failed'}:
            store.submit_answer(pid, session, decision['requestId'], CUSTOM_SUBMISSION)
        if status == 'resume_failed':
            with store._open_store(pid) as (_, directory, _, data):
                data['decisions'][decision['requestId']]['status'] = status
                store._write_raw(directory, data)
    if asset_changed:
        assert projects.execute(parse_command({
            'type': 'asset.updateMetadata', 'commandId': uuid4(), 'projectId': pid,
            'payload': {'assetId': asset.id, 'name': 'Updated brief.md'},
            'expectedVersions': [{'objectType': 'asset', 'id': asset.id, 'revision': asset.revision}],
        }), session=session).status == 'applied'
    with store._open_store(pid) as (_, directory, _, before):
        file = store._file(directory)
        original_bytes = file.read_bytes() if file.is_file() else None
    journaled, resume = threading.Event(), threading.Event()

    def pause(stage):
        if stage == 'bundle_written':
            journaled.set()
            assert resume.wait(10)

    def fail_load(*args):
        pytest.fail('Decision state must not replay project history')

    monkeypatch.setattr(projects, '_checkpoint', pause)
    command = parse_command({
        'type': 'canvas.show', 'commandId': uuid4(), 'projectId': pid,
        'payload': {'item': {'id': uuid4(), 'projectId': pid, 'kind': 'text',
                             'title': 'Writing', 'binding': {'role': 'empty'}}},
    })
    with ThreadPoolExecutor() as pool:
        publication = pool.submit(projects.execute, command, session=session)
        try:
            assert journaled.wait(5)
            with monkeypatch.context() as patch:
                patch.setattr(projects, '_load', fail_load)
                expected_task = before['tasks'].get(str(tid))
                assert store.get_task(pid, tid) == store.task_for_turn(pid, tid) == expected_task
                state = store.public_state(pid, cid)
                if status == 'absent':
                    assert state == {'tasks': [], 'decisions': []}
                    ordinary = {'commandId': str(uuid4()), 'type': 'asset.writeText'}
                    assert store.record_pending_write(pid, tid, 'ordinary', ordinary, 'input', session=session) is None
                    store.begin_pending_write(pid, tid, ordinary['commandId'], session)
                    assert not file.is_file()
                elif status == 'task':
                    assert state == {'tasks': [expected_task], 'decisions': []}
                else:
                    assert state['decisions'][0]['status'] == ('invalidated' if asset_changed else status)
                    if asset_changed:
                        expected_task = {
                            **expected_task, 'activeDecisionId': None,
                            'pendingContinuationId': None, 'stage': 'interrupted',
                        }
                    assert state['tasks'] == [expected_task]
                assert (file.read_bytes() if file.is_file() else None) == original_bytes
                with pytest.raises(Timeout):
                    store.save_plan(pid, tid, UpdatePlanInput(summary='Concurrent edit'))
        finally:
            resume.set()
        assert publication.result(timeout=5).status == 'applied'
    assert store.public_state(pid, cid) == state
    if asset_changed:
        persisted = json.loads(file.read_text())
        assert persisted['decisions'][decision['requestId']]['status'] == 'invalidated'
        assert persisted['tasks'][str(tid)] == state['tasks'][0]


@pytest.mark.parametrize('operation', ['answer', 'continue', 'read', 'dispatched', 'completed'])
def test_revised_followup_uses_question_turn_before_any_refresh(project, task, tmp_path, operation):
    _, pid, session = project
    store, original = task
    cid, followup = uuid5(pid, 'assistant'), uuid4()
    store.save_plan(pid, original, UpdatePlanInput(summary='First draft'))
    store.begin_task(pid, cid, followup, mode='ask', runtime='default', referenced_asset_ids=[], continue_existing=True)
    decision = store.record_question(pid, followup, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))['decision']
    assert decision['turnId'] == str(followup) and decision['taskId'] == str(original)
    if operation in {'continue', 'dispatched', 'completed'}:
        decision = store.submit_answer(pid, session, decision['requestId'], CUSTOM_SUBMISSION)['decision']
    if operation in {'dispatched', 'completed'}:
        continuation = UUID(decision['continuationId'])
        store.claim_continuation(pid, session, continuation)
        store.mark_model_dispatched(pid, original, continuation)
    if operation == 'completed':
        store.save_plan(pid, continuation, UpdatePlanInput(summary='Finished draft'))
        store.finalize_segment(pid, continuation, reply_text='Done', segment_status='complete')
    with store._open_store(pid) as (_, directory, _, _):
        index = ConversationIndex(directory, pid)
        conversation = index.get(cid)
        conversation['messages'] = [
            {'id': str(followup), 'role': 'user', 'text': 'Earlier'},
            {'id': str(uuid4()), 'role': 'user', 'text': 'Replacement', 'status': 'queued', 'revisionOf': str(followup)},
        ]
        index.save(conversation)
    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    if operation == 'dispatched':
        assert reopened.public_state(pid, cid)['decisions'][0]['status'] == 'status_unknown'
        with pytest.raises(ProjectError) as uncertain:
            reopened.claim_continuation(pid, session, continuation)
        assert uncertain.value.code == 'continuation_status_unknown'
        return
    if operation == 'completed':
        assert reopened.claim_continuation(pid, session, continuation)['state'] == 'already_completed'
        replay = reopened.submit_answer(pid, session, decision['requestId'], CUSTOM_SUBMISSION)
        assert replay['replayed'] and replay['decision'] == {**decision, 'status': 'completed'}
        assert reopened.public_state(pid, cid)['decisions'] == [replay['decision']]
        return
    if operation in {'answer', 'continue'}:
        with pytest.raises(ProjectError) as rejected:
            if operation == 'answer':
                reopened.submit_answer(pid, session, decision['requestId'], CUSTOM_SUBMISSION)
            else:
                reopened.claim_continuation(pid, session, decision['continuationId'])
        assert rejected.value.code == 'decision_version_invalidated'
    assert reopened.public_state(pid, cid)['decisions'] == [{**decision, 'status': 'invalidated'}]


def test_switched_conversation_rejects_mutations_and_filters_public_state(project, task):
    _, pid, session = project
    store, tid = task
    store.save_plan(pid, tid, UpdatePlanInput(summary='Plan'))
    decision = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))['decision']
    new_cid = uuid4()
    with store._open_store(pid) as (_, directory, _, _):
        durable_json(directory / 'agent-runs' / 'conversation.json', {'conversationId': str(new_cid), 'messages': []})
    for mutate in (
        lambda: store.submit_answer(pid, session, decision['requestId'], CUSTOM_SUBMISSION),
        lambda: store.record_question(pid, tid, 'other', AskUserInput(questions=[SAMPLE_QUESTION])),
        lambda: store.save_plan(pid, tid, UpdatePlanInput(summary='Changed')),
        lambda: store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1)),
        lambda: store.begin_task(pid, uuid5(pid, 'assistant'), uuid4(), mode='ask', runtime='default', referenced_asset_ids=[]),
        lambda: store.begin_task(pid, new_cid, tid, mode='ask', runtime='default', referenced_asset_ids=[]),
    ):
        with pytest.raises(ProjectError) as caught:
            mutate()
        assert caught.value.code == 'task_conversation_changed'
    assert store.public_state(pid, new_cid) == {'tasks': [], 'decisions': []}
    assert len(store.public_state(pid, uuid5(pid, 'assistant'))['decisions']) == 1
    fresh = store.begin_task(pid, new_cid, uuid4(), mode='ask', runtime='default', referenced_asset_ids=[], continue_existing=True)
    assert fresh['plan'] is None


@pytest.mark.parametrize('lazy', [False, True], ids=['begun-task', 'lazy-task'])
@pytest.mark.parametrize(('mode', 'runtime', 'plan_only', 'save_plan_only', 'expected_stage'), [
    ('auto', 'default', False, None, 'running'),
    ('auto', 'antigravity', False, None, 'running'),
    ('auto', 'jiuwenswarm', False, None, 'running'),
    ('auto', 'default', False, False, 'running'),
    ('ask', 'default', False, None, 'waiting_confirmation'),
    ('auto', 'default', True, None, 'waiting_confirmation'),
    ('auto', 'default', True, False, 'waiting_confirmation'),
    ('auto', 'default', False, True, 'waiting_confirmation'),
    ('auto', 'antigravity', False, True, 'waiting_confirmation'),
])
def test_save_plan_requires_confirmation_only_for_explicit_planning(
    project, lazy, mode, runtime, plan_only, save_plan_only, expected_stage,
):
    projects, pid, _ = project
    store, tid = DecisionStore(projects), uuid4()
    if lazy:
        with store._open_store(pid) as (_, directory, _, _):
            (directory / 'agent-runs').mkdir(exist_ok=True)
            durable_json(directory / 'agent-runs' / 'conversation.json', {
                'conversationId': str(uuid5(pid, 'assistant')), 'runtime': runtime,
                'messages': [{'role': 'user', 'id': str(tid), 'mode': mode, 'planOnly': plan_only}],
            })
        assert store.get_task(pid, tid) is None
    else:
        store.begin_task(
            pid, uuid5(pid, 'assistant'), tid, mode=mode, runtime=runtime,
            referenced_asset_ids=[], plan_only=plan_only,
        )

    for revision, summary in enumerate(('Initial plan', 'Revised plan'), start=1):
        saved = store.save_plan(pid, tid, UpdatePlanInput(
            summary=summary, steps=['Write storyboard'], planOnly=save_plan_only,
        ))
        persisted = DecisionStore(projects).get_task(pid, tid)
        assert persisted == saved['task']
        assert persisted['mode'] == mode and persisted['runtime'] == runtime
        assert persisted['planOnly'] is (plan_only or save_plan_only is True)
        assert persisted['stage'] == expected_stage
        assert persisted['taskId'] == str(tid)
        assert persisted['planRevision'] == persisted['plan']['revision'] == revision
        assert persisted['plan']['summary'] == summary
        assert persisted['plan']['steps'][0]['content'] == 'Write storyboard'
        assert persisted['confirmedPlanRevision'] is None


def test_plan_saving_revisions_adjustment_and_stale_adjustment(project, task):
    _, pid, session = project
    store, tid = task
    draft = UpdatePlanInput(summary='Inspect and write', steps=[{'content': 'Inspect', 'kind': 'read'}, 'Write'])
    first = store.save_plan(pid, tid, draft)
    assert first['plan']['revision'] == first['task']['planRevision'] == 1
    assert first['task']['stage'] == 'waiting_confirmation'
    assert [step['id'] for step in first['plan']['steps']] == ['step-1', 'step-2']
    assert [step['kind'] for step in first['plan']['steps']] == ['read', 'write']
    assert store.save_plan(pid, tid, draft) == first
    execution_turn = str(uuid4())
    pending = {'commandId': str(uuid4()), 'callId': f'cli:{uuid4()}', 'dispatchState': 'reserved'}
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(stage='executing', confirmedPlanRevision=1, executionContinuationId=execution_turn)
        current['pendingWrites'] = [pending]
        current['acceptedReceipts'] = [{'commandId': 'receipt-1'}]
        store._write_raw(directory, data)
    adjusted = store.adjust_plan(pid, session, tid, PlanAdjustInput(
        planRevision=1, prompt='New requirements', steps=[{'content': 'Inspect draft', 'kind': 'read'}],
    ))
    assert adjusted['planRevision'] == adjusted['plan']['revision'] == 2
    assert adjusted['stage'] == 'waiting_confirmation'
    assert adjusted['confirmedPlanRevision'] is None
    assert adjusted['executionContinuationId'] == execution_turn
    assert adjusted['pendingWrites'] == [pending]
    assert adjusted['acceptedReceipts'] == [{'commandId': 'receipt-1'}]
    current_execution = uuid5(tid, 'execute:2')
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(stage='executing', confirmedPlanRevision=2, executionContinuationId=str(current_execution), pendingWrites=[])
        current['segmentTurnIds'].append(str(current_execution))
        store._write_raw(directory, data)
    with pytest.raises(ProjectError) as caught:
        store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1, prompt='Delayed edit'))
    assert caught.value.code == 'plan_revision_stale'
    assert store.get_task(pid, tid)['confirmedPlanRevision'] == 2
    changed = store.save_plan(pid, current_execution, UpdatePlanInput(summary='New draft', steps=['Write']))['task']
    assert changed['planRevision'] == 3 and changed['confirmedPlanRevision'] is None


def test_identical_refinement_forces_revision_and_repeated_begin_preserves_plan(project, task):
    _, pid, _ = project
    store, tid = task
    draft = UpdatePlanInput(summary='Plan', steps=['Write'])
    store.save_plan(pid, tid, draft)
    original = store.get_task(pid, tid)
    assert store.begin_task(pid, uuid5(pid, 'assistant'), tid, mode='ask', runtime='default', referenced_asset_ids=[]) == original
    new_turn = uuid4()
    continued = store.begin_task(pid, uuid5(pid, 'assistant'), new_turn, mode='ask', runtime='pi', referenced_asset_ids=[], continue_existing=True)
    assert continued['taskId'] == str(tid)
    assert continued['stage'] == 'planning'
    updated = store.save_plan(pid, new_turn, draft)
    assert updated['plan']['revision'] == 2
    assert updated['plan']['updatedAtTurnId'] == str(new_turn)
    assert store.save_plan(pid, new_turn, draft) == updated


@pytest.mark.parametrize('writer', ['first-turn', 'answer-continuation', 'execution-continuation'])
@pytest.mark.parametrize('changed_draft', [False, True])
def test_refinement_rejects_delayed_plan_writes_from_historical_turns(project, task, tmp_path, writer, changed_draft):
    _, pid, _ = project
    store, tid = task
    draft = UpdatePlanInput(summary='Plan', steps=['Write'])
    store.save_plan(pid, tid, draft)
    answer_turn, execution_turn = uuid4(), uuid5(tid, 'execute:1')
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(pendingContinuationId=str(answer_turn), executionContinuationId=str(execution_turn))
        current['segmentTurnIds'].extend([str(answer_turn), str(execution_turn)])
        store._write_raw(directory, data)

    new_turn, cid = uuid4(), uuid5(pid, 'assistant')
    refinement = store.begin_task(
        pid, cid, new_turn, mode='ask', runtime='default', referenced_asset_ids=[], continue_existing=True,
    )
    assert refinement['stage'] == 'planning'
    previous_turn = {'first-turn': tid, 'answer-continuation': answer_turn, 'execution-continuation': execution_turn}[writer]
    delayed = UpdatePlanInput(summary='Late plan', steps=['Rework'], planOnly=True) if changed_draft else draft
    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    with pytest.raises(ProjectError) as caught:
        reopened.save_plan(pid, previous_turn, delayed)
    assert (caught.value.status, caught.value.code) == (409, 'plan_revision_stale')
    assert reopened.get_task(pid, tid) == refinement

    revised = reopened.save_plan(pid, new_turn, draft)['task']
    assert (revised['stage'], revised['planRevision'], revised['confirmedPlanRevision']) == ('waiting_confirmation', 2, None)
    with pytest.raises(ProjectError) as caught:
        reopened.save_plan(pid, previous_turn, delayed)
    assert caught.value.code == 'plan_revision_stale'
    assert reopened.get_task(pid, tid) == revised


@pytest.mark.parametrize(('summary', 'new_question'), [
    pytest.param('Original plan', False, id='identical-plan'),
    pytest.param('Revised plan', False, id='changed-plan'),
    pytest.param('Revised plan', True, id='new-question-with-plan'),
    pytest.param(None, True, id='new-question-without-plan'),
])
def test_saved_answer_waits_for_continuation_before_new_mutations(project, task, tmp_path, summary, new_question):
    _, pid, session = project
    store, tid = task
    original = AskUserInput(questions=[SAMPLE_QUESTION], plan='Original plan')
    request = store.record_question(pid, tid, 'question', original)['decision']
    saved = store.submit_answer(pid, session, request['requestId'], CUSTOM_SUBMISSION)

    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    for turn_id in (tid, UUID(saved['continuationId'])):
        with pytest.raises(ProjectError) as caught:
            if new_question:
                reopened.record_question(pid, turn_id, 'late-question', AskUserInput(questions=[SAMPLE_QUESTION], plan=summary))
            else:
                reopened.save_plan(pid, turn_id, UpdatePlanInput(summary=summary))
        assert (caught.value.status, caught.value.code) == (409, 'plan_revision_stale')

    assert reopened.record_question(pid, tid, 'question', original) == {
        'decision': saved['decision'], 'task': saved['task'],
    }
    assert reopened.submit_answer(pid, session, request['requestId'], CUSTOM_SUBMISSION) == {**saved, 'replayed': True}
    assert reopened.public_state(pid, uuid5(pid, 'assistant')) == {
        'tasks': [saved['task']], 'decisions': [saved['decision']],
    }


@pytest.mark.parametrize('segment', ['answer', 'execution'])
def test_only_active_continuation_can_save_while_it_has_plan_authority(project, task, segment):
    _, pid, session = project
    store, tid = task
    original = UpdatePlanInput(summary='Original plan')
    if segment == 'answer':
        decision = store.record_question(pid, tid, 'question', AskUserInput(
            questions=[SAMPLE_QUESTION], plan=original.summary,
        ))['decision']
        saved = store.submit_answer(pid, session, decision['requestId'], CUSTOM_SUBMISSION)
        active_turn = UUID(saved['continuationId'])
    else:
        store.save_plan(pid, tid, original)
        active_turn = uuid5(tid, 'execute:1')
    inactive_turn = uuid4()
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        if segment == 'answer':
            current.update(stage='resuming', executionContinuationId=str(inactive_turn))
            data['decisions'][decision['requestId']]['status'] = 'resuming'
        else:
            current.update(
                stage='executing', confirmedPlanRevision=1, executionContinuationId=str(active_turn),
                pendingContinuationId=str(inactive_turn),
            )
        current['segmentTurnIds'].extend([str(active_turn), str(inactive_turn)])
        store._write_raw(directory, data)

    draft = UpdatePlanInput(summary='Current continuation plan')
    for other_turn in (tid, inactive_turn):
        with pytest.raises(ProjectError) as caught:
            store.save_plan(pid, other_turn, draft)
        assert caught.value.code == 'plan_revision_stale'
    assert store.get_task(pid, tid) == current
    revised = store.save_plan(pid, active_turn, draft)['task']
    assert revised['planRevision'] == 2
    assert revised['plan']['updatedAtTurnId'] == str(active_turn)
    assert revised['stage'] == 'waiting_confirmation'
    assert revised['confirmedPlanRevision'] is None
    if segment == 'answer':
        assert store.save_plan(pid, active_turn, draft)['task'] == revised
    with pytest.raises(ProjectError) as caught:
        store.save_plan(pid, tid, original)
    assert caught.value.code == 'plan_revision_stale'
    assert store.get_task(pid, tid) == revised


@pytest.mark.parametrize(('plan_only', 'legacy_plan_only'), [
    pytest.param(None, False, id='implicit-steps'),
    pytest.param(True, False, id='plan-only-activation'),
    pytest.param(True, True, id='legacy-plan-only-execution'),
])
def test_execution_continuation_replays_only_its_pending_plan(project, task, tmp_path, plan_only, legacy_plan_only):
    _, pid, _ = project
    store, tid = task
    summary = 'Revised plan\n- Review\n- Render'
    steps = [{'content': 'Review', 'kind': 'inspection'}, 'Render'] if plan_only else []
    draft = UpdatePlanInput(summary=summary, steps=steps, planOnly=plan_only)
    original = (
        UpdatePlanInput(summary=summary, steps=steps, planOnly=False)
        if plan_only else UpdatePlanInput(summary='Original plan')
    )
    store.save_plan(pid, tid, original)
    execution_turn = uuid5(tid, 'execute:1')
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(
            stage='executing', confirmedPlanRevision=1, executionContinuationId=str(execution_turn),
            planOnly=legacy_plan_only,
        )
        current['segmentTurnIds'].append(str(execution_turn))
        store._write_raw(directory, data)

    if legacy_plan_only:
        conflicting = UpdatePlanInput(summary='Conflicting legacy edit', planOnly=False)
        with pytest.raises(ProjectError) as caught:
            store.save_plan(pid, execution_turn, conflicting)
        assert (caught.value.status, caught.value.code) == (409, 'plan_revision_stale')
        assert store.get_task(pid, tid) == current
    elif plan_only:
        unchanged = store.save_plan(pid, execution_turn, original)
        assert unchanged['task'] == current
        assert store.save_plan(pid, execution_turn, original) == unchanged
    saved = store.save_plan(pid, execution_turn, draft)
    assert saved['plan']['revision'] == saved['task']['planRevision'] == 2
    assert saved['plan']['updatedAtTurnId'] == str(execution_turn)
    assert saved['task']['stage'] == 'waiting_confirmation'
    assert saved['task']['confirmedPlanRevision'] is None
    assert saved['task']['planOnly'] is bool(plan_only)

    decisions_file = directory / 'agent-runs' / 'decisions.json'
    contents = decisions_file.read_bytes()
    os.utime(decisions_file, (1_700_000_000, 1_700_000_000))
    modified_at = decisions_file.stat().st_mtime_ns
    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    assert reopened.save_plan(pid, execution_turn, draft) == saved
    replay_steps = [
        {'content': 'Review', 'kind': 'inspection' if plan_only else 'write'},
        {'content': 'Render', 'kind': 'write'},
    ]
    equivalent = UpdatePlanInput(summary=summary, steps=replay_steps, planOnly=False if plan_only is None else None)
    assert reopened.save_plan(pid, execution_turn, equivalent) == saved

    for change in (
        {'summary': 'Changed summary'}, {'steps': ['Review', 'Deliver']},
        {'steps': list(reversed(replay_steps))},
        {'steps': [{'content': 'Review', 'kind': 'read'}, 'Render']},
        {'planOnly': not plan_only},
    ):
        changed = UpdatePlanInput.model_validate({**draft.model_dump(), **change})
        with pytest.raises(ProjectError) as caught:
            reopened.save_plan(pid, execution_turn, changed)
        assert (caught.value.status, caught.value.code) == (409, 'plan_revision_stale')
    with pytest.raises(ProjectError) as caught:
        reopened.save_plan(pid, tid, draft)
    assert caught.value.code == 'plan_revision_stale'
    with pytest.raises(ProjectError) as caught:
        reopened.record_question(pid, execution_turn, 'late-question', AskUserInput(questions=[SAMPLE_QUESTION]))
    assert caught.value.code == 'plan_revision_stale'
    assert decisions_file.read_bytes() == contents
    assert decisions_file.stat().st_mtime_ns == modified_at

    new_turn = uuid4()
    refinement = reopened.begin_task(
        pid, uuid5(pid, 'assistant'), new_turn, mode='ask', runtime='default',
        referenced_asset_ids=[], plan_only=bool(plan_only), continue_existing=True,
    )
    assert refinement['taskId'] == str(tid) and refinement['stage'] == 'planning'
    with pytest.raises(ProjectError) as caught:
        reopened.save_plan(pid, execution_turn, draft)
    assert caught.value.code == 'plan_revision_stale'
    assert reopened.save_plan(pid, new_turn, draft)['plan']['revision'] == 3


def test_late_question_with_plan_cannot_overwrite_refinement_but_can_replay_original_receipt(project, task):
    _, pid, _ = project
    store, tid = task
    original = AskUserInput(questions=[SAMPLE_QUESTION], plan='Original plan')
    request = store.record_question(pid, tid, 'original', original)['decision']
    new_turn, cid = uuid4(), uuid5(pid, 'assistant')
    refinement = store.begin_task(
        pid, cid, new_turn, mode='ask', runtime='default', referenced_asset_ids=[], continue_existing=True,
    )
    assert store.record_question(pid, tid, 'original', original) == {
        'decision': {**request, 'status': 'invalidated'}, 'task': refinement,
    }
    changed = AskUserInput(questions=[SAMPLE_QUESTION], plan='Updated plan')
    with pytest.raises(ProjectError) as caught:
        store.record_question(pid, tid, 'original', changed)
    assert caught.value.code == 'command_conflict'
    for delayed in (changed, AskUserInput(questions=[SAMPLE_QUESTION])):
        with pytest.raises(ProjectError) as caught:
            store.record_question(pid, tid, 'delayed', delayed)
        assert caught.value.code == 'plan_revision_stale'
    assert store.get_task(pid, tid) == refinement

    new_question = store.record_question(pid, new_turn, 'current', changed)
    assert new_question['decision']['turnId'] == str(new_turn)
    assert new_question['task']['stage'] == 'waiting_input'
    assert new_question['task']['planRevision'] == 2


@pytest.mark.parametrize('writer', ['first-turn', 'answer-continuation', 'execution-continuation'])
def test_user_adjustment_revokes_original_draft_turn_without_reassigning_it(project, task, tmp_path, writer):
    _, pid, session = project
    store, tid = task
    author = tid
    if writer == 'answer-continuation':
        question = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))
        request_id = question['decision']['requestId']
        saved = store.submit_answer(pid, session, request_id, CUSTOM_SUBMISSION)
        author = UUID(saved['continuationId'])
        with store._open_store(pid) as (_, directory, _, data):
            data['tasks'][str(tid)]['stage'] = 'resuming'
            data['decisions'][request_id]['status'] = 'resuming'
            store._write_raw(directory, data)
    elif writer == 'execution-continuation':
        store.save_plan(pid, tid, UpdatePlanInput(summary='Original plan'))
        author = uuid5(tid, 'execute:1')
        with store._open_store(pid) as (_, directory, _, data):
            current = data['tasks'][str(tid)]
            current.update(stage='executing', confirmedPlanRevision=1, executionContinuationId=str(author))
            current['segmentTurnIds'].append(str(author))
            store._write_raw(directory, data)

    original = UpdatePlanInput(summary='Plan A')
    revision = 2 if writer == 'execution-continuation' else 1
    assert store.save_plan(pid, author, original)['plan']['revision'] == revision
    adjusted = store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=revision, prompt='Plan B'))
    assert adjusted['plan']['updatedAtTurnId'] == str(author)
    assert adjusted['latestTurnId'] == str(tid)
    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    for delayed in (original, UpdatePlanInput(summary='Plan B')):
        with pytest.raises(ProjectError) as caught:
            reopened.save_plan(pid, author, delayed)
        assert caught.value.code == 'plan_revision_stale'
    with pytest.raises(ProjectError) as caught:
        reopened.record_question(pid, author, 'late-question', AskUserInput(questions=[SAMPLE_QUESTION], plan='Plan A'))
    assert caught.value.code == 'plan_revision_stale'
    assert reopened.get_task(pid, tid) == adjusted

    new_turn, cid = uuid4(), uuid5(pid, 'assistant')
    reopened.begin_task(pid, cid, new_turn, mode='ask', runtime='default', referenced_asset_ids=[], continue_existing=True)
    draft = UpdatePlanInput(summary='Plan B')
    revised = reopened.save_plan(pid, new_turn, draft)['task']
    assert (revised['stage'], revised['planRevision'], revised['confirmedPlanRevision']) == ('waiting_confirmation', revision + 2, None)
    assert revised['plan']['updatedAtTurnId'] == str(new_turn)
    assert reopened.save_plan(pid, new_turn, draft)['task'] == revised


@pytest.mark.parametrize('user_adjusted', [False, True])
def test_reopen_legacy_plan_requires_proof_of_draft_turn_authority(project, task, tmp_path, user_adjusted):
    _, pid, session = project
    store, tid = task
    original = UpdatePlanInput(summary='Plan A')
    store.save_plan(pid, tid, original)
    if user_adjusted:
        store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1, prompt='Plan B'))
    with store._open_store(pid) as (_, directory, _, data):
        existing = data['tasks'][str(tid)]
        existing['plan'].pop('modelAuthored')
        store._write_raw(directory, data)

    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    if user_adjusted:
        with pytest.raises(ProjectError) as caught:
            reopened.save_plan(pid, tid, original)
        assert caught.value.code == 'plan_revision_stale'
        assert reopened.get_task(pid, tid) == existing
    else:
        assert reopened.save_plan(pid, tid, original)['task'] == existing
        assert reopened.save_plan(pid, tid, UpdatePlanInput(summary='New draft'))['plan']['revision'] == 2


def test_plan_revision_preserves_only_unchanged_step_evidence(project, task):
    _, pid, session = project
    store, tid = task
    store.save_plan(pid, tid, UpdatePlanInput(summary='Plan', steps=['Completed', 'Failed']))
    with store._open_store(pid) as (_, directory, _, data):
        steps = data['tasks'][str(tid)]['plan']['steps']
        steps[0].update(status='completed', operationId='completed-operation')
        steps[1].update(status='failed', operationId='failed-operation')
        store._write_raw(directory, data)
    unchanged = store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1))
    first, second = unchanged['plan']['steps']
    assert first['status'] == 'completed' and first['operationId'] == 'completed-operation'
    assert second['status'] == 'pending' and 'operationId' not in second
    new_turn = uuid4()
    store.begin_task(pid, uuid5(pid, 'assistant'), new_turn, mode='ask', runtime='default', referenced_asset_ids=[], continue_existing=True)
    changed = store.adjust_plan(pid, session, tid, PlanAdjustInput(
        planRevision=2, expectedTurnId=new_turn, prompt='- Revised work\n- Failed', retainStepIds=[],
    ))
    assert all(step['status'] == 'pending' and 'operationId' not in step for step in changed['plan']['steps'])


def test_user_can_keep_completed_write_while_revising_existing_plan(project, task, tmp_path):
    _, pid, session = project
    store, tid = task
    store.save_plan(pid, tid, UpdatePlanInput(summary='- Write storyboard\n- Render'))
    operation_id = str(uuid5(tid, 'plan:1:step-1'))
    with store._open_store(pid) as (_, directory, _, data):
        data['tasks'][str(tid)]['plan']['steps'][0].update(status='completed', operationId=operation_id)
        store._write_raw(directory, data)
    turn = uuid4()
    before = store.begin_task(
        pid, uuid5(pid, 'assistant'), turn, mode='ask', runtime='default',
        referenced_asset_ids=[], continue_existing=True,
    )
    assert before['stage'] == 'planning'
    draft = UpdatePlanInput(summary='- Write storyboard')

    with pytest.raises(ProjectError) as caught:
        store.save_plan(pid, turn, draft)
    assert caught.value.code == 'plan_step_reexecution_required'
    with pytest.raises(ProjectError) as missing_choice:
        store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1, prompt=draft.summary))
    assert missing_choice.value.code == 'plan_confirmation_required'
    for previous_turn in (None, tid):
        with pytest.raises(ProjectError) as stale_turn:
            store.adjust_plan(pid, session, tid, PlanAdjustInput(
                planRevision=1, expectedTurnId=previous_turn, prompt=draft.summary, retainStepIds=['step-1'],
            ))
        assert stale_turn.value.code == 'plan_revision_stale'
    assert store.get_task(pid, tid) == before

    adjusted = store.adjust_plan(pid, session, tid, PlanAdjustInput(
        planRevision=1, expectedTurnId=turn, prompt=draft.summary, retainStepIds=['step-1'],
    ))
    assert adjusted['stage'] == 'waiting_confirmation' and adjusted['confirmedPlanRevision'] is None
    assert adjusted['planRevision'] == 2
    assert adjusted['plan']['updatedAtTurnId'] == str(turn)
    assert adjusted['plan']['steps'][0]['operationId'] == operation_id

    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    with pytest.raises(ProjectError) as stale:
        reopened.save_plan(pid, turn, draft)
    assert stale.value.code == 'plan_revision_stale'
    assert reopened.get_task(pid, tid) == adjusted


@pytest.mark.parametrize(('step_status', 'explicit_operation_id'), [
    pytest.param('completed', True, id='completed-step'),
    pytest.param('pending', True, id='recorded-receipt'),
    pytest.param('pending', False, id='legacy-step-with-receipt'),
])
@pytest.mark.parametrize(('original', 'revised', 'retained_index'), [
    pytest.param(
        {'summary': 'Duration: 8 seconds', 'steps': ['Write storyboard', 'Render']},
        {'summary': 'Duration: 8 seconds', 'steps': ['Write storyboard', 'Render', 'Review']},
        'confirm', id='explicit-append',
    ),
    pytest.param(
        {'summary': 'Deliverables', 'steps': ['Write storyboard', 'Render']},
        {'summary': 'Deliverables', 'steps': [
            'Write storyboard', 'Render', {'content': 'Limit all deliverables to 12 seconds', 'kind': 'write'},
        ]},
        'confirm', id='explicit-append-shared-requirement',
    ),
    pytest.param(
        {'summary': 'Deliverables', 'steps': [
            'Write storyboard', {'content': 'Read brief', 'kind': 'read'},
            {'content': 'Inspect renders', 'kind': 'inspection'},
        ]},
        PlanAdjustInput(planRevision=1, retainStepIds=['step-1'], steps=[
            {'content': 'Read updated brief', 'kind': 'read'},
            {'content': 'Write storyboard', 'kind': 'write'},
            {'content': 'Inspect renders', 'kind': 'inspection'},
        ]),
        1, id='explicit-user-adjust-mixed-kinds',
    ),
    pytest.param(
        {'summary': 'Storyboard deliverables', 'steps': ['Write storyboard', 'Set storyboard duration to 12 seconds']},
        {'summary': 'Storyboard deliverables', 'steps': ['Set storyboard duration to 12 seconds', 'Write storyboard']},
        'confirm', id='explicit-dependent-reorder',
    ),
    pytest.param(
        {'summary': 'Storyboard deliverables', 'steps': ['Write storyboard', 'Set storyboard duration to 12 seconds']},
        PlanAdjustInput(planRevision=1, steps=[
            {'content': 'Set storyboard duration to 12 seconds', 'kind': 'write'},
            {'content': 'Write storyboard', 'kind': 'write'},
        ], retainStepIds=[]),
        None, id='explicit-user-adjust-redoes-dependent-write',
    ),
    pytest.param(
        {'summary': 'Deliverables', 'steps': ['Write storyboard', {'content': 'Inspect renders', 'kind': 'inspection'}]},
        PlanAdjustInput(planRevision=1, steps=[
            {'content': 'Inspect renders', 'kind': 'inspection'},
            {'content': 'Write storyboard', 'kind': 'write'},
        ], retainStepIds=['step-1']),
        1, id='explicit-user-adjust-keeps-independent-write',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds', 'steps': ['Write storyboard', 'Render', 'Review']},
        {'summary': 'Duration: 8 seconds', 'steps': ['Review', 'Write storyboard']},
        'confirm', id='explicit-remove-and-reorder',
    ),
    pytest.param(
        {'summary': '1. Write storyboard\n2. Render'},
        {'summary': '1. Write storyboard\n2. Render\n3. Review'},
        'confirm', id='markdown-append',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n- Render preview\n- Review'},
        {'summary': '- Write storyboard\n- Render preview\n- Review\n- Limit all deliverables to 12 seconds'},
        'confirm', id='markdown-append-shared-requirement',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds\n\n- Write storyboard\n- Render\n\nUse the project brief.'},
        {'summary': 'Duration: 8 seconds\n\n- Write storyboard\n- Render\n- Review\n\nUse the project brief.'},
        'confirm', id='markdown-append-with-unchanged-prose',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds\n\n- Write storyboard\n- Render'},
        {'summary': 'Duration: 12 seconds\n\n- Write storyboard\n- Render\n- Review'},
        'confirm', id='markdown-append-with-changed-prose',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n- Render'},
        {'summary': '- Write storyboard\n- Render\n- Write storyboard'},
        'confirm', id='markdown-append-duplicate-step',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n- Render'},
        {'summary': '- Write storyboard\n- Render\n  - Review'},
        'confirm', id='markdown-append-nested-step',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds\n- Write storyboard\n- Render\n\nUse the project brief.'},
        {'summary': 'Duration: 8 seconds\n1. Render\n2. Write storyboard\n\nUse the project brief.'},
        'confirm', id='markdown-reorder',
    ),
    pytest.param(
        {'summary': 'Deliverables\n  - Write storyboard\n  - Render'},
        {'summary': 'Deliverables\n  - Render\n  - Write storyboard\n  - Review'},
        'confirm', id='markdown-indented-bullet-append-and-reorder',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n- Render'},
        PlanAdjustInput(planRevision=1, prompt='- Render\n- Write storyboard\n- Review'),
        'confirm', id='markdown-adjust-append-and-reorder',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n- Render'},
        {'summary': '- Render\n- Review\n- Write storyboard'},
        'confirm', id='markdown-reorder-and-insert-middle',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds\n\n- Write storyboard\n- Render'},
        {'summary': 'Duration: 12 seconds\n\n- Render\n- Write storyboard\n- Review'},
        'confirm', id='markdown-reorder-and-append-with-changed-prose',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n- Set duration to 8 seconds'},
        {'summary': '- Set duration to 12 seconds\n- Write storyboard\n- Review'},
        'confirm', id='markdown-reorder-and-append-with-changed-requirement-step',
    ),
    pytest.param(
        {'summary': 'Deliverables\n   1) Write storyboard\n   2) Render'},
        {'summary': 'Deliverables\n   1) Render\n   2) Write storyboard'},
        'confirm', id='markdown-indented-numbered-reorder',
    ),
    pytest.param(
        {'summary': '  1. Write storyboard\n  2. Render'},
        {'summary': '  1. Render\n  2. Write storyboard\n  3. Review'},
        'confirm', id='markdown-legacy-indented-numbered-append-and-reorder',
    ),
    pytest.param(
        {'summary': '1. Write storyboard\n2. Render\n3. Review'},
        {'summary': '1. Write storyboard\n2. Review'},
        'confirm', id='markdown-remove',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n- Render preview\n- Review'},
        {'summary': '- Render preview\n- Review'},
        'confirm', id='markdown-remove-executed-write',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n- Render preview\n- Review'},
        {'summary': '- Create the storyboard\n- Render preview\n- Review'},
        'confirm', id='markdown-reword-executed-write',
    ),
    pytest.param(
        {'summary': '1. Write storyboard\n2. Render\n3. Review'},
        PlanAdjustInput(planRevision=1, prompt='1. Write storyboard\n2. Review'),
        'confirm', id='markdown-remove-user-without-selection',
    ),
    pytest.param(
        {'summary': '1. Write storyboard\n2. Render\n3. Review'},
        PlanAdjustInput(planRevision=1, prompt='1. Write storyboard\n2. Review', retainStepIds=['step-1']),
        0, id='markdown-remove-user-retains-write',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n- Render preview\n- Review'},
        PlanAdjustInput(
            planRevision=1, prompt='- Create the storyboard\n- Render preview\n- Review', retainStepIds=[],
        ),
        None, id='markdown-reword-user-redoes-write',
    ),
    pytest.param(
        {'summary': '1. Write storyboard\n2. Render\n3. Review'},
        AskUserInput(questions=[SAMPLE_QUESTION], plan='1. Write storyboard\n2. Review'),
        'confirm', id='markdown-remove-through-question',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds\n- Write storyboard\n- Render\n- Review\n\nUse the project brief.'},
        {'summary': 'Duration: 8 seconds\n1. Review\n2. Write storyboard\n\nUse the project brief.'},
        'confirm', id='markdown-remove-and-reorder',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds', 'steps': ['Write storyboard', 'Render']},
        {'summary': 'Duration: 12 seconds', 'steps': ['Write storyboard', 'Render']},
        'confirm', id='changed-explicit-requirements',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds\n- Write storyboard\n- Render'},
        {'summary': 'Duration: 12 seconds\n- Write storyboard\n- Render'},
        'confirm', id='changed-markdown-prose',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n- Set duration to 8 seconds'},
        {'summary': '- Write storyboard\n- Set duration to 12 seconds'},
        'confirm', id='changed-markdown-list-requirement',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n- Set duration to 8 seconds'},
        {'summary': '- Write storyboard'},
        'confirm', id='removed-markdown-list-requirement',
    ),
    pytest.param(
        {'summary': '- Write storyboard\n  Use the project brief.\n- Render'},
        {'summary': '- Render\n  Use the project brief.\n- Write storyboard'},
        'confirm', id='moved-markdown-step-detail',
    ),
    pytest.param(
        {'summary': 'Deliverables\n- Write storyboard\n  - Render'},
        {'summary': 'Deliverables\n- Render\n  - Write storyboard\n- Review'},
        'confirm', id='markdown-nested-bullets',
    ),
    pytest.param(
        {'summary': '  - Write storyboard\n  - Render'},
        {'summary': '  - Render\n  - Write storyboard'},
        'confirm', id='markdown-legacy-ambiguous-first-bullet',
    ),
    pytest.param(
        {'summary': 'Deliverables\n```text\n  - Write storyboard\n  - Render\n```'},
        {'summary': 'Deliverables\n```text\n  - Render\n  - Write storyboard\n```'},
        'confirm', id='markdown-fenced-code',
    ),
    pytest.param(
        {'summary': 'Deliverables\n\n    - Write storyboard\n    - Render'},
        {'summary': 'Deliverables\n\n    - Render\n    - Write storyboard'},
        'confirm', id='markdown-indented-code',
    ),
    pytest.param(
        {'summary': 'Deliverables\n  - Write storyboard\n  - Render\n\n    Use the project brief.'},
        {'summary': 'Deliverables\n  - Render\n  - Write storyboard\n\n    Use the project brief.'},
        'confirm', id='markdown-indented-list-with-attached-note',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds', 'steps': ['Write storyboard', 'Render']},
        {'summary': 'Duration: 8 seconds', 'steps': ['Write storyboard', 'Render', 'Write storyboard']},
        'confirm', id='duplicate-added',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds', 'steps': ['Write storyboard', 'Write storyboard', 'Render']},
        {'summary': 'Duration: 8 seconds', 'steps': ['Render', 'Write storyboard']},
        'confirm', id='duplicate-removed',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds', 'steps': ['Write storyboard', 'Render', 'Render']},
        {'summary': 'Duration: 8 seconds', 'steps': ['Render', 'Write storyboard', 'Render']},
        'confirm', id='reorder-with-unrelated-duplicates',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds', 'steps': ['Write storyboard', 'Render']},
        {'summary': 'Duration: 8 seconds', 'steps': [{'content': 'Write storyboard', 'kind': 'inspection'}, 'Render']},
        'confirm', id='changed-step-kind',
    ),
    pytest.param(
        {'summary': 'Duration: 8 seconds', 'steps': ['Write storyboard', 'Render']},
        {'summary': 'Duration: 8 seconds', 'steps': ['Write final script', 'Render']},
        'confirm', id='changed-step-content',
    ),
])
def test_revised_plan_keeps_unambiguous_step_receipt(
    project, task, tmp_path, original, revised, retained_index, step_status, explicit_operation_id,
):
    projects, pid, session = project
    store, tid = task
    store.save_plan(pid, tid, UpdatePlanInput(**original))

    execution_turn = uuid5(tid, 'execute:1')
    operation_id = str(uuid5(tid, 'plan:1:step-1'))
    call_id = f'cli:{operation_id}'
    command_id = UUID(call_id.removeprefix('cli:'))
    command = parse_command({
        'type': 'asset.writeText', 'commandId': command_id, 'projectId': pid,
        'payload': {'name': 'storyboard.md', 'text': '8-second storyboard'},
    })
    receipt = projects.execute(command, session=session, source='agent')
    assert receipt.status == 'applied'
    receipt_data = receipt.model_dump(mode='json')
    execution_journal_entry = {
        'commandId': str(command_id), 'callId': call_id, 'turnId': str(execution_turn),
        'type': command.type, 'status': receipt.status, 'receipt': receipt_data,
        'changed': receipt_data['changed'], 'jobIds': receipt_data['jobIds'],
    }
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(stage='executing', confirmedPlanRevision=1, executionContinuationId=str(execution_turn))
        current['segmentTurnIds'].append(str(execution_turn))
        current['acceptedReceipts'].append(execution_journal_entry)
        current['plan']['steps'][0]['status'] = step_status
        if explicit_operation_id:
            current['plan']['steps'][0]['operationId'] = operation_id
        current['plan']['steps'][1]['operationId'] = str(uuid5(tid, 'plan:1:step-2'))
        store._write_raw(directory, data)

    if retained_index == 'confirm':
        before = store.get_task(pid, tid)
        with pytest.raises(ProjectError) as caught:
            if isinstance(revised, PlanAdjustInput):
                store.adjust_plan(pid, session, tid, revised)
            elif isinstance(revised, AskUserInput):
                store.record_question(pid, execution_turn, 'revise-with-question', revised)
            else:
                store.save_plan(pid, execution_turn, UpdatePlanInput(**revised))
        assert (caught.value.status, caught.value.code) == (409, 'plan_step_reexecution_required')
        reopened_projects = CreationProjects(LocalProjects(tmp_path))
        reopened = DecisionStore(reopened_projects)
        assert reopened.get_task(pid, tid) == before
        assert reopened.public_state(pid, before['conversationId'])['decisions'] == []
        assert reopened_projects.receipt(pid, command_id) == receipt
        return

    if isinstance(revised, PlanAdjustInput):
        saved = store.adjust_plan(pid, session, tid, revised)
    else:
        saved = store.save_plan(pid, execution_turn, UpdatePlanInput(**revised))['task']
    reopened_projects = CreationProjects(LocalProjects(tmp_path))
    reopened = DecisionStore(reopened_projects).get_task(pid, tid)
    assert reopened == saved
    assert reopened['planRevision'] == reopened['plan']['revision'] == 2
    assert reopened['stage'] == 'waiting_confirmation'
    assert reopened['confirmedPlanRevision'] is None
    assert reopened['executionContinuationId'] == str(execution_turn)
    assert reopened['acceptedReceipts'] == [execution_journal_entry]
    assert reopened_projects.receipt(pid, command_id) == receipt
    if isinstance(revised, PlanAdjustInput) and revised.steps is not None:
        assert reopened['plan']['summary'] == original['summary']
        assert [(step['content'], step['kind']) for step in reopened['plan']['steps']] == [
            (step.content, step.kind) for step in revised.steps
        ]
    for index, step in enumerate(reopened['plan']['steps']):
        if index == retained_index:
            assert step['content'] == 'Write storyboard'
            assert step['status'] == 'completed'
            assert f"cli:{step['operationId']}" == reopened['acceptedReceipts'][0]['callId']
        else:
            assert step['status'] == 'pending'
            assert 'operationId' not in step


def test_reintroducing_removed_write_requires_a_choice_for_the_current_revision(project, task, tmp_path):
    projects, pid, session = project
    store, tid = task
    storyboard = {'content': 'Write storyboard', 'kind': 'write'}
    review = {'content': 'Review project brief', 'kind': 'read'}
    inspect = {'content': 'Inspect renders', 'kind': 'inspection'}
    original = UpdatePlanInput(summary='Deliverables', steps=[storyboard, review])
    store.save_plan(pid, tid, original)
    turn = uuid5(tid, 'execute:1')
    operation_id = str(uuid5(tid, 'plan:1:step-1'))
    call_id = f'cli:{operation_id}'
    command_id = UUID(call_id.removeprefix('cli:'))
    command = parse_command({
        'type': 'asset.writeText', 'commandId': command_id, 'projectId': pid,
        'payload': {'name': 'storyboard.md', 'text': 'Original storyboard'},
    })
    receipt = projects.execute(command, session=session, source='agent')
    assert receipt.status == 'applied'
    entry = {
        'commandId': str(command_id), 'callId': call_id, 'turnId': str(turn), 'type': command.type,
        'status': receipt.status, 'receipt': receipt.model_dump(mode='json'),
    }
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(stage='executing', confirmedPlanRevision=1, executionContinuationId=str(turn))
        current['segmentTurnIds'].append(str(turn))
        current['acceptedReceipts'].append(entry)
        current['plan']['steps'][0].update(status='completed', operationId=operation_id)
        store._write_raw(directory, data)

    approved = store.get_task(pid, tid)
    assert store.save_plan(pid, turn, original)['task'] == approved
    removed = store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1, steps=[review], retainStepIds=[]))
    assert removed['planRevision'] == 2 and removed['confirmedPlanRevision'] is None
    assert removed['acceptedReceipts'] == [entry]
    reopened_projects = CreationProjects(LocalProjects(tmp_path))
    reopened = DecisionStore(reopened_projects)
    turn = uuid5(tid, 'execute:2')
    with reopened._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(stage='executing', confirmedPlanRevision=2, executionContinuationId=str(turn))
        current['segmentTurnIds'].append(str(turn))
        reopened._write_raw(directory, data)

    before = reopened.get_task(pid, tid)
    restored_steps = [review, storyboard, inspect]
    with pytest.raises(ProjectError) as caught:
        reopened.save_plan(pid, turn, UpdatePlanInput(summary='Deliverables', steps=restored_steps))
    assert (caught.value.status, caught.value.code) == (409, 'plan_step_reexecution_required')
    assert reopened.get_task(pid, tid) == before
    assert reopened_projects.receipt(pid, command_id) == receipt
    assert [asset.name for asset in reopened_projects.snapshot(pid).assets] == ['storyboard.md']

    read_only = reopened.save_plan(pid, turn, UpdatePlanInput(summary='Deliverables', steps=[review, inspect]))['task']
    assert read_only['planRevision'] == 3 and read_only['confirmedPlanRevision'] is None
    assert read_only['acceptedReceipts'] == [entry]
    with pytest.raises(ProjectError) as stale:
        reopened.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=2, steps=restored_steps, retainStepIds=[]))
    assert stale.value.code == 'plan_revision_stale'
    restored = reopened.adjust_plan(pid, session, tid, PlanAdjustInput(
        planRevision=3, steps=restored_steps, retainStepIds=[],
    ))
    assert restored['planRevision'] == 4 and restored['confirmedPlanRevision'] is None
    assert restored['stage'] == 'waiting_confirmation'
    assert restored['acceptedReceipts'] == [entry]
    assert restored['plan']['steps'][1] == {'id': 'step-2', **storyboard, 'status': 'pending'}
    assert DecisionStore(CreationProjects(LocalProjects(tmp_path))).get_task(pid, tid) == restored


def test_forced_plan_revision_requires_choice_with_unmatched_write_receipt(project, task):
    projects, pid, session = project
    store, tid = task
    draft = UpdatePlanInput(summary='- Write storyboard')
    store.save_plan(pid, tid, draft)
    turn = uuid5(tid, 'execute:1')
    call_id = f'cli:{uuid4()}'
    command_id = UUID(call_id.removeprefix('cli:'))
    command = parse_command({
        'type': 'asset.writeText', 'commandId': command_id, 'projectId': pid,
        'payload': {'name': 'storyboard.md', 'text': 'Original storyboard'},
    })
    receipt = projects.execute(command, session=session, source='agent')
    assert receipt.status == 'applied'
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(stage='executing', confirmedPlanRevision=1, executionContinuationId=str(turn))
        current['segmentTurnIds'].append(str(turn))
        current['acceptedReceipts'].append({
            'commandId': str(command_id), 'callId': call_id, 'turnId': str(turn), 'type': command.type,
            'status': receipt.status, 'receipt': receipt.model_dump(mode='json'),
        })
        store._write_raw(directory, data)

    before = store.get_task(pid, tid)
    assert store.save_plan(pid, turn, draft)['task'] == before
    with pytest.raises(ProjectError) as caught:
        store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1))
    assert (caught.value.status, caught.value.code) == (409, 'plan_step_reexecution_required')
    assert store.get_task(pid, tid) == before
    assert projects.receipt(pid, command_id) == receipt


@pytest.mark.parametrize(('journal', 'entry'), [
    pytest.param('pendingWrites', {'type': 'asset.writeText', 'dispatchState': 'dispatched'}, id='unresolved-write'),
    pytest.param('acceptedReceipts', {
        'type': 'query', 'status': 'verified', 'receipt': {'status': 'verified', 'stepId': 'step-1'},
    }, id='verified-read'),
    pytest.param('acceptedReceipts', {
        'type': 'complete_step', 'status': 'verified', 'receipt': {'status': 'verified', 'stepId': 'step-1'},
    }, id='verified-inspection'),
    pytest.param('acceptedReceipts', {
        'type': 'asset.writeText', 'status': 'rejected', 'retryable': True,
    }, id='retryable-rejection'),
])
def test_revised_write_draft_distinguishes_unmatched_pending_writes_from_other_evidence(project, task, journal, entry):
    _, pid, session = project
    store, tid = task
    review = {'content': 'Review project brief', 'kind': 'read'}
    store.save_plan(pid, tid, UpdatePlanInput(summary='Deliverables', steps=[review]))
    turn = uuid5(tid, 'execute:1')
    call_id = f'cli:{uuid4()}'
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(stage='executing', confirmedPlanRevision=1, executionContinuationId=str(turn))
        current['segmentTurnIds'].append(str(turn))
        current[journal].append({
            'commandId': str(UUID(call_id.removeprefix('cli:'))), 'callId': call_id, 'turnId': str(turn), **entry,
        })
        store._write_raw(directory, data)
    write = PlanAdjustInput(planRevision=1, steps=[review, 'Write storyboard'], retainStepIds=[])
    if journal == 'pendingWrites':
        before = store.get_task(pid, tid)
        with pytest.raises(ProjectError) as caught:
            store.adjust_plan(pid, session, tid, write)
        assert (caught.value.status, caught.value.code) == (409, 'continuation_status_unknown')
        assert store.get_task(pid, tid) == before
    else:
        model_draft = UpdatePlanInput(summary='Deliverables', steps=write.steps)
        revised = store.save_plan(pid, turn, model_draft)['task']
        assert revised['planRevision'] == 2 and revised['confirmedPlanRevision'] is None
        assert revised[journal][0]['callId'] == call_id


@pytest.mark.parametrize(('write_state', 'retained', 'expected_error'), [
    ('dispatched', ['step-1'], None),
    ('dispatched', [], 'continuation_status_unknown'),
    ('applied', ['step-1'], None),
    ('applied', [], None),
    ('applied', None, 'plan_step_reexecution_required'),
    ('retryable_rejection', None, None),
])
def test_adjusted_plan_retains_only_selected_executed_steps(project, task, tmp_path, write_state, retained, expected_error):
    projects, pid, session = project
    store, tid = task
    store.save_plan(pid, tid, UpdatePlanInput(summary='- Write storyboard\n- Render'))
    execution_turn = uuid5(tid, 'execute:1')
    operation_id = str(uuid5(tid, 'plan:1:step-1'))
    call_id = f'cli:{operation_id}'
    command_id = UUID(call_id.removeprefix('cli:'))
    command = parse_command({
        'type': 'asset.writeText', 'commandId': command_id, 'projectId': pid,
        'payload': {'name': 'storyboard.md', 'text': 'Storyboard'},
    })
    entry = {'commandId': str(command_id), 'callId': call_id, 'turnId': str(execution_turn), 'type': command.type}
    if write_state == 'retryable_rejection':
        entry.update(status='rejected', retryable=True, receipt={'status': 'rejected', 'retryable': True})
    else:
        receipt = projects.execute(command, session=session, source='agent')
        assert receipt.status == 'applied'
        if write_state == 'dispatched':
            entry.update(dispatchState='dispatched', command=command.model_dump(mode='json'))
        else:
            entry.update(status='applied', receipt=receipt.model_dump(mode='json'))

    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(stage='executing', confirmedPlanRevision=1, executionContinuationId=str(execution_turn))
        current['segmentTurnIds'].append(str(execution_turn))
        journal = 'pendingWrites' if write_state == 'dispatched' else 'acceptedReceipts'
        current[journal].append(entry)
        if write_state == 'applied':
            current['plan']['steps'][0].update(status='completed', operationId=operation_id)
        store._write_raw(directory, data)

    adjustment = PlanAdjustInput(
        planRevision=1, prompt='- Review\n- Write storyboard\n- Limit all deliverables to 12 seconds',
        retainStepIds=retained,
    )
    if expected_error:
        before = store.get_task(pid, tid)
        with pytest.raises(ProjectError) as caught:
            store.adjust_plan(pid, session, tid, adjustment)
        assert (caught.value.status, caught.value.code) == (409, expected_error)
        assert DecisionStore(CreationProjects(LocalProjects(tmp_path))).get_task(pid, tid) == before
        return
    revised = store.adjust_plan(pid, session, tid, adjustment)
    reopened_projects = CreationProjects(LocalProjects(tmp_path))
    reopened = DecisionStore(reopened_projects)
    assert reopened.get_task(pid, tid) == revised
    assert revised['planRevision'] == 2
    assert revised['stage'] == 'waiting_confirmation'
    assert revised['confirmedPlanRevision'] is None
    assert revised[journal] == [entry]
    review, storyboard, requirement = revised['plan']['steps']
    assert review['status'] == 'pending' and 'operationId' not in review
    assert requirement['status'] == 'pending' and 'operationId' not in requirement
    assert storyboard['id'] == 'step-2'
    if retained:
        assert storyboard['status'] == ('completed' if write_state == 'applied' else 'pending')
        assert storyboard['operationId'] == operation_id
        assert reopened_projects.receipt(pid, command_id) == receipt
        if write_state == 'applied':
            with pytest.raises(ProjectError) as caught:
                reopened.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=2, prompt='- Review'))
            assert caught.value.code == 'plan_step_reexecution_required'
            assert reopened.get_task(pid, tid) == revised
    else:
        assert storyboard['status'] == 'pending'
        assert 'operationId' not in storyboard
        if write_state == 'applied':
            assert reopened_projects.receipt(pid, command_id) == receipt


@pytest.mark.parametrize(('plan_revision', 'retained', 'prompt'), [
    pytest.param(2, ['step-1'], '- Write storyboard\n- Review', id='stale-revision'),
    pytest.param(1, ['step-3'], '- Write storyboard\n- Review', id='unknown-id'),
    pytest.param(1, ['step-1'], '- Write a different storyboard\n- Review', id='changed-step'),
    pytest.param(1, ['step-1'], '- Write storyboard\n- Write storyboard', id='ambiguous-match'),
    pytest.param(1, ['step-1', 'step-1'], '- Write storyboard\n- Review', id='duplicate-id'),
    pytest.param(1, ['step-2'], '- Write storyboard\n- Render', id='missing-evidence'),
])
def test_adjusted_plan_rejects_invalid_retained_steps_atomically(project, task, plan_revision, retained, prompt):
    _, pid, session = project
    store, tid = task
    store.save_plan(pid, tid, UpdatePlanInput(summary='- Write storyboard\n- Render'))
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(stage='executing', confirmedPlanRevision=1)
        current['plan']['steps'][0].update(status='completed', operationId=str(uuid5(tid, 'plan:1:step-1')))
        store._write_raw(directory, data)
    before = store.get_task(pid, tid)

    with pytest.raises(ProjectError) as caught:
        store.adjust_plan(pid, session, tid, PlanAdjustInput(
            planRevision=plan_revision, prompt=prompt, retainStepIds=retained,
        ))
    assert (caught.value.status, caught.value.code) == (409, 'plan_revision_stale')
    assert store.get_task(pid, tid) == before


@pytest.mark.parametrize('newer_stage', ['completed', 'abandoned', 'waiting_input'])
def test_begin_task_never_resurrects_an_older_plan(project, task, newer_stage):
    _, pid, _ = project
    store, old_tid = task
    store.save_plan(pid, old_tid, UpdatePlanInput(summary='Old plan', steps=['Old step']))
    with store._open_store(pid) as (_, directory, _, data):
        data['tasks'][str(old_tid)]['stage'] = 'interrupted'
        store._write_raw(directory, data)
    newer_tid = uuid4()
    store.begin_task(pid, uuid5(pid, 'assistant'), newer_tid, mode='ask', runtime='default', referenced_asset_ids=[])
    if newer_stage == 'waiting_input':
        store.record_question(pid, newer_tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))
    else:
        with store._open_store(pid) as (_, directory, _, data):
            data['tasks'][str(newer_tid)]['stage'] = newer_stage
            store._write_raw(directory, data)
    fresh_tid = uuid4()
    fresh = store.begin_task(pid, uuid5(pid, 'assistant'), fresh_tid, mode='ask', runtime='default', referenced_asset_ids=[], continue_existing=True)
    assert fresh['taskId'] == str(fresh_tid) and fresh['plan'] is None
    if newer_stage == 'waiting_input':
        assert store.get_task(pid, newer_tid)['stage'] == 'interrupted'
        assert store.public_state(pid, uuid5(pid, 'assistant'))['decisions'][0]['status'] == 'invalidated'


def test_related_versions_track_plan_and_assets_but_ignore_canvas_layout():
    task = {'taskId': str(uuid4()), 'planRevision': 1, 'referencedAssetIds': ['asset-1', 'asset-1']}
    snapshot = {'assets': [{'id': 'asset-1', 'revision': 2, 'fingerprint': 'sha256:old'}], 'canvasItems': [{'revision': 1}]}
    decision = {'relatedVersions': capture_related_versions(snapshot, task)}
    assert [item['objectType'] for item in decision['relatedVersions']] == ['plan', 'asset']
    assert related_versions_valid(snapshot, task, decision)
    assert not related_versions_valid(snapshot, task, {'relatedVersions': decision['relatedVersions'][:1]})
    snapshot['canvasItems'][0]['revision'] += 1
    assert related_versions_valid(snapshot, task, decision)
    for change in ({'revision': 3}, {'fingerprint': 'sha256:new'}, {'trashedAt': 'now'}):
        changed = deepcopy(snapshot)
        changed['assets'][0].update(change)
        assert not related_versions_valid(changed, task, decision)
    assert not related_versions_valid({'assets': []}, task, decision)
    assert not related_versions_valid(snapshot, dict(task, planRevision=2), decision)
    assert not related_versions_valid(snapshot, dict(task, taskId=str(uuid4())), decision)
    assert not related_versions_valid(snapshot, None, decision)


def test_persisted_question_invalidates_after_plan_change(project, task, tmp_path):
    _, pid, session = project
    store, tid = task
    recorded = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION], plan='Original plan'))
    assert recorded['decision']['planRevision'] == 1
    store.save_plan(pid, tid, UpdatePlanInput(summary='Changed plan'))
    with pytest.raises(ProjectError) as caught:
        store.submit_answer(pid, session, recorded['decision']['requestId'], CUSTOM_SUBMISSION)
    assert caught.value.code == 'decision_version_invalidated'
    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    persisted = reopened.get_task(pid, tid)
    assert persisted['stage'] == 'interrupted'
    assert persisted['activeDecisionId'] is None
    assert persisted['pendingContinuationId'] is None
    state = reopened.public_state(pid, uuid5(pid, 'assistant'))
    assert state['decisions'][0]['status'] == 'invalidated'
    assert state['tasks'] == [persisted]


@pytest.mark.parametrize('read_before_submit', [False, True])
def test_legacy_stale_saved_answer_cannot_be_replayed_after_reopen(project, task, tmp_path, read_before_submit):
    _, pid, session = project
    store, tid = task
    decision = store.record_question(
        pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION], plan='Original plan'),
    )['decision']
    request_id = decision['requestId']
    saved = store.submit_answer(pid, session, request_id, CUSTOM_SUBMISSION)
    with store._open_store(pid) as (_, directory, _, data):
        revised = data['tasks'][str(tid)]
        store._apply_plan_update_locked(revised, 'Changed plan', [], str(tid))
        revised['stage'] = 'waiting_confirmation'
        store._write_raw(directory, data)

    expected_task = {**revised, 'activeDecisionId': None, 'pendingContinuationId': None}
    expected_decision = {**saved['decision'], 'status': 'invalidated'}
    expected_state = {'tasks': [expected_task], 'decisions': [expected_decision]}
    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    if read_before_submit:
        assert reopened.public_state(pid, uuid5(pid, 'assistant')) == expected_state
    with pytest.raises(ProjectError) as caught:
        reopened.submit_answer(pid, session, request_id, CUSTOM_SUBMISSION)
    assert caught.value.code == 'decision_version_invalidated'

    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    with reopened._open_store(pid) as (_, _, _, persisted):
        assert persisted['tasks'][str(tid)] == expected_task
        assert persisted['decisions'][request_id] == expected_decision
    assert reopened.public_state(pid, uuid5(pid, 'assistant')) == expected_state


@pytest.mark.parametrize('new_answer_saved', [False, True])
def test_legacy_superseded_question_cannot_change_new_question_state(project, task, new_answer_saved):
    _, pid, session = project
    store, tid = task
    question = AskUserInput(questions=[SAMPLE_QUESTION])
    first = store.record_question(pid, tid, 'first', question)['decision']
    saved = store.submit_answer(pid, session, first['requestId'], CUSTOM_SUBMISSION)
    with store._open_store(pid) as (_, directory, _, data):
        data['tasks'][str(tid)]['stage'] = 'resuming'
        data['decisions'][first['requestId']]['status'] = 'resuming'
        store._write_raw(directory, data)
    second = store.record_question(pid, UUID(saved['continuationId']), 'second', question)['decision']
    with store._open_store(pid) as (_, directory, _, data):
        data['decisions'][first['requestId']]['status'] = 'answer_saved'
        store._write_raw(directory, data)
    assert first['relatedVersions'] == second['relatedVersions']
    current_pending = None
    if new_answer_saved:
        latest = store.submit_answer(pid, session, second['requestId'], CUSTOM_SUBMISSION)
        current_pending = latest['continuationId']

    with pytest.raises(ProjectError) as caught:
        store.submit_answer(pid, session, first['requestId'], CUSTOM_SUBMISSION)
    assert caught.value.code == 'decision_version_invalidated'
    current_task = store.get_task(pid, tid)
    assert current_task['activeDecisionId'] == second['requestId']
    assert current_task['pendingContinuationId'] == current_pending
    assert current_task['stage'] == ('answer_saved' if new_answer_saved else 'waiting_input')
    assert store.submit_answer(pid, session, second['requestId'], CUSTOM_SUBMISSION)['replayed'] is new_answer_saved


def test_invalidating_current_question_keeps_other_continuation_evidence(project, task):
    _, pid, session = project
    store, tid = task
    question = AskUserInput(questions=[SAMPLE_QUESTION], plan='Original plan')
    first = store.record_question(pid, tid, 'first', question)['decision']
    saved = store.submit_answer(pid, session, first['requestId'], CUSTOM_SUBMISSION)
    with store._open_store(pid) as (_, directory, _, data):
        data['decisions'][first['requestId']]['status'] = 'resuming'
        data['tasks'][str(tid)]['stage'] = 'resuming'
        store._write_raw(directory, data)
    current_continuation = UUID(saved['continuationId'])
    second = store.record_question(pid, current_continuation, 'second', question)['decision']
    store.save_plan(pid, current_continuation, UpdatePlanInput(summary='Changed plan'))

    state = store.public_state(pid, uuid5(pid, 'assistant'))
    assert state['decisions'] == [
        {**saved['decision'], 'status': 'resuming'},
        {**second, 'status': 'invalidated'},
    ]
    current_task = state['tasks'][0]
    assert current_task['stage'] == 'interrupted'
    assert current_task['activeDecisionId'] is None
    assert current_task['pendingContinuationId'] == saved['continuationId']


@pytest.mark.parametrize('status', ['completed', 'resuming', 'status_unknown'])
def test_started_continuation_answer_replay_preserves_receipt_after_plan_change(project, task, status):
    _, pid, session = project
    store, tid = task
    decision = store.record_question(
        pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION], plan='Original plan'),
    )['decision']
    request_id = decision['requestId']
    saved = store.submit_answer(pid, session, request_id, CUSTOM_SUBMISSION)
    with store._open_store(pid) as (_, directory, _, data):
        data['tasks'][str(tid)]['stage'] = 'resuming'
        data['decisions'][request_id]['status'] = 'resuming'
        store._write_raw(directory, data)
    store.save_plan(pid, UUID(saved['continuationId']), UpdatePlanInput(summary='Changed plan'))
    if status != 'resuming':
        with store._open_store(pid) as (_, directory, _, data):
            data['decisions'][request_id]['status'] = status
            store._write_raw(directory, data)

    replay = store.submit_answer(pid, session, request_id, CUSTOM_SUBMISSION)
    assert replay['replayed'] is True
    assert replay['status'] == status
    assert replay['continuationId'] == saved['continuationId']
    assert replay['decision'] == {**saved['decision'], 'status': status}
    with pytest.raises(ProjectError) as caught:
        store.submit_answer(pid, session, request_id, DecisionAnswerSubmit(answers=[
            AnswerItemInput(questionId='duration', source='options', selectedOptionIds=['15s']),
        ]))
    assert caught.value.code == 'decision_answer_conflict'


def test_referenced_asset_deleted_before_question_prevents_continuation(project, tmp_path):
    projects, pid, session = project
    store, tid, cid = DecisionStore(projects), uuid4(), uuid5(pid, 'assistant')
    asset = _write_text_asset(projects, pid, session, 'brief.md')
    original = store.begin_task(pid, cid, tid, mode='ask', runtime='default', referenced_asset_ids=[str(asset.id)])
    _delete_asset(projects, pid, session, asset)

    question = AskUserInput(questions=[SAMPLE_QUESTION], plan='Proposed plan')
    with pytest.raises(ProjectError) as caught:
        store.record_question(pid, tid, 'question', question)
    assert (caught.value.status, caught.value.code) == (409, 'decision_version_invalidated')

    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    with pytest.raises(ProjectError) as caught:
        reopened.submit_answer(pid, session, uuid5(tid, 'ask_user:question'), CUSTOM_SUBMISSION)
    assert caught.value.code == 'missing_object'
    assert reopened.public_state(pid, cid) == {'tasks': [original], 'decisions': []}


@pytest.mark.parametrize('answer_saved', [False, True])
@pytest.mark.parametrize('entry_point', ['submit', 'public_state', 'question_replay'])
def test_pending_decision_with_omitted_asset_version_is_invalidated(project, tmp_path, answer_saved, entry_point):
    projects, pid, session = project
    store, tid, cid = DecisionStore(projects), uuid4(), uuid5(pid, 'assistant')
    asset = _write_text_asset(projects, pid, session, 'brief.md')
    store.begin_task(pid, cid, tid, mode='ask', runtime='default', referenced_asset_ids=[str(asset.id)])
    question = AskUserInput(questions=[SAMPLE_QUESTION])
    recorded = store.record_question(pid, tid, 'question', question)
    request_id = recorded['decision']['requestId']
    if answer_saved:
        recorded = store.submit_answer(pid, session, request_id, CUSTOM_SUBMISSION)

    _delete_asset(projects, pid, session, asset)
    legacy_versions = [entry for entry in recorded['decision']['relatedVersions'] if entry['objectType'] == 'plan']
    with store._open_store(pid) as (_, directory, _, data):
        data['decisions'][request_id]['relatedVersions'] = legacy_versions
        store._write_raw(directory, data)

    expected_decision = {**recorded['decision'], 'relatedVersions': legacy_versions, 'status': 'invalidated'}
    expected_task = {**recorded['task'], 'stage': 'interrupted', 'activeDecisionId': None, 'pendingContinuationId': None}
    expected_state = {'tasks': [expected_task], 'decisions': [expected_decision]}
    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    if entry_point == 'public_state':
        assert reopened.public_state(pid, cid) == expected_state
    elif entry_point == 'question_replay':
        with pytest.raises(ProjectError) as caught:
            reopened.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION], plan='Changed input'))
        assert caught.value.code == 'command_conflict'
        assert reopened.get_task(pid, tid) == recorded['task']
        assert reopened.record_question(pid, tid, 'question', question) == {
            'decision': expected_decision, 'task': expected_task,
        }
    with pytest.raises(ProjectError) as caught:
        reopened.submit_answer(pid, session, request_id, CUSTOM_SUBMISSION)
    assert (caught.value.status, caught.value.code) == (409, 'decision_version_invalidated')

    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    with reopened._open_store(pid) as (_, _, _, persisted):
        assert persisted['decisions'][request_id] == expected_decision
        assert persisted['tasks'][str(tid)] == expected_task
    assert reopened.record_question(pid, tid, 'question', question) == {
        'decision': expected_decision, 'task': expected_task,
    }


@pytest.mark.parametrize('answer_saved', [False, True])
def test_public_state_invalidates_deleted_asset_without_execution_recovery(project, tmp_path, answer_saved):
    projects, pid, session = project
    store, tid, cid = DecisionStore(projects), uuid4(), uuid5(pid, 'assistant')
    asset = _write_text_asset(projects, pid, session, 'brief.md')
    unrelated_asset = _write_text_asset(projects, pid, session, 'unrelated.md')
    store.begin_task(pid, cid, tid, mode='ask', runtime='default', referenced_asset_ids=[str(asset.id)])
    _delete_asset(projects, pid, session, unrelated_asset)
    question = AskUserInput(questions=[SAMPLE_QUESTION])
    decision = store.record_question(pid, tid, 'question', question)['decision']
    assert store.record_question(pid, tid, 'question', question)['decision'] == decision
    assert decision['relatedVersions'][1]['revision'] == asset.revision
    item_id = uuid4()
    assert projects.execute(parse_command({
        'type': 'canvas.show', 'commandId': uuid4(), 'projectId': pid,
        'payload': {'item': {'id': item_id, 'projectId': pid, 'kind': 'text', 'title': 'Unrelated', 'binding': {'role': 'empty'}}},
    }), session=session).status == 'applied'
    assert projects.execute(parse_command({
        'type': 'canvas.move', 'commandId': uuid4(), 'projectId': pid,
        'payload': {'items': [{'itemId': item_id, 'position': {'x': 300, 'y': 400}}]},
        'expectedVersions': [{'objectType': 'canvas_item', 'id': item_id, 'revision': 1}],
    }), session=session).status == 'applied'
    assert store.public_state(pid, cid)['decisions'][0]['status'] == 'waiting_input'
    if answer_saved:
        saved = store.submit_answer(pid, session, decision['requestId'], CUSTOM_SUBMISSION)
        assert saved['status'] == 'answer_saved'
        assert saved['continuationId'] == saved['task']['pendingContinuationId']
    _delete_asset(projects, pid, session, asset)
    reopened = DecisionStore(CreationProjects(LocalProjects(tmp_path)))
    state = reopened.public_state(pid, cid)
    assert state['decisions'][0]['status'] == 'invalidated'
    assert state['tasks'][0]['stage'] == 'interrupted'
    assert state['tasks'][0]['activeDecisionId'] is None
    assert state['tasks'][0]['pendingContinuationId'] is None
    assert reopened.get_task(pid, tid) == state['tasks'][0]
    with pytest.raises(ProjectError) as caught:
        reopened.submit_answer(pid, session, decision['requestId'], CUSTOM_SUBMISSION)
    assert caught.value.code == 'decision_version_invalidated'


def test_failed_atomic_save_publishes_neither_question_nor_plan(project, task, monkeypatch):
    _, pid, _ = project
    store, tid = task
    original = store.get_task(pid, tid)
    with monkeypatch.context() as patch:
        def fail_write(*args, **kwargs):
            raise OSError('Injected persistence failure')
        patch.setattr('opendirector.agent.decisions.durable_json', fail_write)
        with pytest.raises(OSError, match='Injected'):
            store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION], plan='Proposed plan'))
    assert store.get_task(pid, tid) == original
    assert store.public_state(pid, uuid5(pid, 'assistant'))['decisions'] == []


def test_prompt_blocks_include_exact_answers_versions_and_execution_evidence(project, task):
    _, pid, session = project
    store, tid = task
    recorded = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION], plan='Draft'))
    saved = store.submit_answer(pid, session, recorded['decision']['requestId'], CUSTOM_SUBMISSION)
    block = build_continuation_prompt_block(saved['task'], saved['decision'])
    assert '12 秒，最后留 3 秒空镜' in block
    assert '"currentPlanRevision": 1' in block
    assert saved['continuationId'] in block
    executing = deepcopy(saved['task'])
    executing.update(confirmedPlanRevision=1, executionContinuationId=str(uuid4()), acceptedReceipts=[{'commandId': 'already-done'}])
    operation_id = str(uuid4())
    executing['plan']['steps'][0]['operationId'] = operation_id
    block = build_execution_prompt_block(executing)
    assert '"confirmedPlanRevision": 1' in block
    assert operation_id in block and 'already-done' in block
    assert executing['executionContinuationId'] in block


def test_background_authority_is_scoped_to_one_running_turn(project, task):
    projects, pid, session = project
    _, tid = task
    cid = uuid5(pid, 'assistant')
    store = DecisionStore(projects, is_running_turn=lambda p, c, t: (p, c, t) == (pid, cid, tid))
    with store._open_store(pid) as (_, directory, _, _):
        durable_json(directory / 'agent-runs' / 'conversation.json', {
            'conversationId': str(uuid4()), 'messages': [],
            'archivedConversations': [{'conversationId': str(cid), 'messages': []}]})
    assert store.begin_task(pid, cid, tid, mode='ask', runtime='default', referenced_asset_ids=[])['taskId'] == str(tid)
    with pytest.raises(ProjectError) as unaccepted:
        store.begin_task(pid, cid, uuid4(), mode='ask', runtime='default', referenced_asset_ids=[])
    assert unaccepted.value.code == 'task_conversation_changed'
    assert store.save_plan(pid, tid, UpdatePlanInput(summary='Background'))['task']['planRevision'] == 1
    with pytest.raises(ProjectError) as denied:
        store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1))
    assert denied.value.code == 'task_conversation_changed'
    store.is_running_turn = lambda *_: False
    with pytest.raises(ProjectError) as stopped:
        store.save_plan(pid, tid, UpdatePlanInput(summary='Stale'))
    assert stopped.value.code == 'task_conversation_changed'

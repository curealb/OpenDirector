"""Decision-state contracts using real project storage, without API or runtime tools."""
from copy import deepcopy
import json
from uuid import UUID, uuid4, uuid5

import pytest
from pydantic import ValidationError

from opendirector.agent.decisions import (
    AnswerItemInput, AskUserInput, DecisionAnswerSubmit, DecisionStore,
    PlanAdjustInput, PlanConfirmInput, PlanDraftInput, QuestionItemModel,
    UpdatePlanInput, build_continuation_prompt_block, build_execution_prompt_block,
    capture_related_versions, extract_plan_steps, normalize_answers,
    related_versions_valid, strip_recommended_marker,
)
from opendirector.application.creation_history import CreationHistory
from opendirector.domain.agent_runtime import ASK_SUPPORTED_RUNTIMES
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
    ('ask', 'default', False, None, 'waiting_confirmation'),
    ('auto', 'default', True, None, 'waiting_confirmation'),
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
    accepted = {'commandId': str(uuid4()), 'callId': 'accepted-write', 'turnId': execution_turn,
                'type': 'asset.writeText', 'status': 'applied'}
    with store._open_store(pid) as (_, directory, _, data):
        current = data['tasks'][str(tid)]
        current.update(stage='executing', confirmedPlanRevision=1, executionContinuationId=execution_turn)
        current['pendingWrites'] = [{'commandId': 'pending-1'}]
        current['acceptedReceipts'] = [accepted]
        store._write_raw(directory, data)
    adjusted = store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1, prompt='New requirements\n- Write'))
    assert adjusted['planRevision'] == adjusted['plan']['revision'] == 2
    assert adjusted['stage'] == 'waiting_confirmation'
    assert adjusted['confirmedPlanRevision'] is None
    assert adjusted['executionContinuationId'] == execution_turn
    assert adjusted['pendingWrites'] == [{'commandId': 'pending-1'}]
    assert adjusted['acceptedReceipts'] == [accepted]
    with store._open_store(pid) as (_, directory, _, data):
        data['tasks'][str(tid)].update(stage='executing', confirmedPlanRevision=2)
        store._write_raw(directory, data)
    with pytest.raises(ProjectError) as caught:
        store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1, prompt='Delayed edit'))
    assert caught.value.code == 'plan_revision_stale'
    assert store.get_task(pid, tid)['confirmedPlanRevision'] == 2
    changed = store.save_plan(pid, tid, UpdatePlanInput(summary='New draft', steps=['Write']))['task']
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


def test_plan_revision_preserves_only_unchanged_step_evidence(project, task):
    _, pid, session = project
    store, tid = task
    store.save_plan(pid, tid, UpdatePlanInput(summary='Plan', steps=['Completed', 'Failed']))
    completed_op, failed_op = str(uuid4()), str(uuid4())
    with store._open_store(pid) as (_, directory, _, data):
        steps = data['tasks'][str(tid)]['plan']['steps']
        steps[0].update(status='completed', operationId=completed_op)
        steps[1].update(status='failed', operationId=failed_op)
        store._write_raw(directory, data)
    unchanged = store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1))
    first, second = unchanged['plan']['steps']
    assert first['status'] == 'completed' and first['operationId'] == completed_op
    assert second['status'] == 'pending' and second['operationId'] != failed_op
    changed = store.save_plan(pid, tid, UpdatePlanInput(summary='Changed requirements', steps=['Completed', 'Failed']))
    assert all(step['status'] == 'pending' and step['operationId'] not in {completed_op, second['operationId']}
               for step in changed['plan']['steps'])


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


def test_persisted_question_invalidates_after_plan_change(project, task):
    _, pid, session = project
    store, tid = task
    recorded = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION], plan='Original plan'))
    assert recorded['decision']['planRevision'] == 1
    store.save_plan(pid, tid, UpdatePlanInput(summary='Changed plan'))
    with pytest.raises(ProjectError) as caught:
        store.submit_answer(pid, session, recorded['decision']['requestId'], CUSTOM_SUBMISSION)
    assert caught.value.code == 'decision_version_invalidated'
    state = store.public_state(pid, uuid5(pid, 'assistant'))
    assert state['decisions'][0]['status'] == 'invalidated'
    assert state['tasks'][0]['activeDecisionId'] is None


def test_public_state_invalidates_deleted_asset_without_execution_recovery(project, task):
    projects, pid, session = project
    store, tid = task
    assert projects.execute(parse_command({
        'type': 'asset.writeText', 'commandId': uuid4(), 'projectId': pid,
        'payload': {'name': 'brief.md', 'text': 'Original brief'},
    }), session=session).status == 'applied'
    asset = projects.snapshot(pid).assets[-1]
    with store._open_store(pid) as (_, directory, _, data):
        data['tasks'][str(tid)]['referencedAssetIds'] = [str(asset.id)]
        store._write_raw(directory, data)
    decision = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))['decision']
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
    assert store.public_state(pid, uuid5(pid, 'assistant'))['decisions'][0]['status'] == 'waiting_input'
    # Delete through the real service, including its dependency preview contract.
    preview = CreationHistory(projects).delete_preview(pid, [asset.id], clear_history=False)
    receipt = projects.execute(parse_command({
        'type': 'asset.delete', 'commandId': uuid4(), 'projectId': pid,
        'payload': {'assetIds': [asset.id], 'clearHistory': False},
        'expectedVersions': [{'objectType': 'asset', 'id': asset.id, 'revision': asset.revision}],
        'expectedPreview': preview['fingerprint'],
    }), session=session)
    assert receipt.status == 'applied'
    state = store.public_state(pid, uuid5(pid, 'assistant'))
    assert state['decisions'][0]['status'] == 'invalidated'
    assert state['tasks'][0]['stage'] == 'waiting_input'
    with pytest.raises(ProjectError) as caught:
        store.submit_answer(pid, session, decision['requestId'], CUSTOM_SUBMISSION)
    assert caught.value.code == 'decision_version_invalidated'


def test_failed_atomic_save_publishes_neither_question_nor_plan(project, task, monkeypatch):
    _, pid, _ = project
    store, tid = task
    original = store.get_task(pid, tid)
    with monkeypatch.context() as patch:
        def fail_write(*args):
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

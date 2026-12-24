import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import multiprocessing
import os
import threading
from uuid import UUID, uuid4, uuid5

from fastapi.testclient import TestClient
from filelock import Timeout
import pytest

from opendirector.agent import catalog, conversations as disk_store, native
from opendirector.agent.context import RunContext
from opendirector.agent.decisions import AskUserInput, DecisionAnswerSubmit, DecisionStore, UpdatePlanInput, step_operation_id
from opendirector.agent.gateway import ToolGateway
from opendirector.agent.references import TurnReference
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector_api import agent
from opendirector_api.main import create_app
from test_assistant_conversations import _memory_directory, _memory_records, _memory_wait, empty_skills, frames

pytestmark = pytest.mark.cpu


@pytest.fixture
def configured_agent(tmp_path, monkeypatch):
    return configure_agent(tmp_path, monkeypatch)


def configure_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)
    config = dict(id=str(uuid4()), modelId='test-model', kind='agent', url='http://models.test/v1',
                  connectionType='api', protocol='openai', authMode='none', apiKey='')
    monkeypatch.setattr(ModelConfigs, 'resolve', lambda *args, **kwargs: dict(config))
    monkeypatch.setattr(ModelConfigs, 'list', lambda self: [dict(config)])
    return LocalProjects(tmp_path)


@pytest.fixture
def fake_default_agent(configured_agent, monkeypatch):
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', ask_stream)
    return configured_agent


async def ask_stream(runtimes, run, **payload):
    gateway = ToolGateway(runtimes.business, run)
    try:
        yield await ask_event(gateway, 'cli:ask-1', **payload)
        yield {'type': 'delta', 'text': '请先确认成片时长。'}
    finally:
        await gateway.close()


def open_project(client, name):
    project_id = str(uuid4())
    root = f'/api/creation/projects/{project_id}'
    assert client.post(root + '/commands', json={
        'type': 'project.create', 'projectId': project_id, 'commandId': str(uuid4()), 'payload': {'name': name},
    }).status_code == 200
    assert client.post(root + '/open').status_code == 200
    return project_id, root


def session_headers():
    return {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}


def read_decision(client, root, request_id):
    return next(d for d in client.get(root + '/assistant').json()['decisions'] if d['requestId'] == request_id)


SAMPLE_QUESTIONS = [{
    'id': 'duration', 'question': '视频成片的目标时长是多少？', 'multiSelect': False, 'required': True,
    'options': [
        {'id': '8s', 'label': '8 秒（推荐）', 'impact': '标准节奏'},
        {'id': '5s', 'label': '5 秒', 'impact': '快节奏'},
        {'id': '15s', 'label': '15 秒', 'impact': '舒缓叙事'},
    ],
}]


async def ask_event(gateway, call_id, questions=SAMPLE_QUESTIONS, **payload):
    outcome = await gateway.call(call_id, 'ask_user', {'questions': questions, **payload})
    assert outcome.error is None, outcome.error
    return {'type': 'decision', 'decision': outcome.value['decision'], 'task': outcome.value['task']}


def ask_turn(client, root, text, *, turn_id=None, runtime='default', **fields):
    response = client.post(root + '/assistant/turns', json={
        'id': str(turn_id or uuid4()), 'runtime': runtime, 'mode': 'ask', 'text': text, **fields,
    })
    assert response.status_code == 200, response.text
    end = frames(response)[-1]
    assert end['error'] is None, end['error']
    return end['conversation']


def submit_answer(client, root, decision, question_id, source, **fields):
    response = client.post(root + f"/assistant/decisions/{decision['requestId']}/answers", json={
        'answers': [{'questionId': question_id, 'source': source, **fields}],
    })
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('followup_has_reference', [False, True])
def test_task_segments_preserve_turn_references(configured_agent, monkeypatch, followup_has_reference):
    runs = []
    followup_continuation_id = None

    async def stream(runtimes, run):
        runs.append(run)
        gateway = ToolGateway(runtimes.business, run)
        try:
            summary = await gateway.call('summary', 'read_project', {})
            assert summary.error is None, summary.error
            assert summary.value.get('turnReferences', []) == [ref.observation() for ref in run.turn_references]
            known = (*run.earlier_references, *run.turn_references)
            if known:
                resolved = await gateway.call('references', 'read_project', {
                    'referenceIds': [str(ref.id) for ref in known],
                })
                assert resolved.error is None, resolved.error
                assert resolved.value['turnReferences'] == [ref.observation() for ref in known]
            if run.task_stage == 'planning':
                yield await ask_event(gateway, 'ask-duration')
            elif run.task_stage == 'resuming' and str(run.turn_id) == followup_continuation_id:
                yield await ask_event(gateway, 'ask-again')
            elif run.task_stage == 'resuming':
                saved = await gateway.call('plan', 'update_plan', {
                    'summary': 'Inspect the selected sources',
                    'steps': [{'content': 'Inspect references', 'kind': 'inspection'}],
                })
                assert saved.error is None, saved.error
                yield {'type': 'task', 'task': saved.value['task']}
            elif run.task_stage == 'executing':
                step = run.current_plan['steps'][0]
                checked = await gateway.call(f"cli:{step['operationId']}", 'complete_step', {
                    'stepId': step['id'], 'summary': 'Selected sources inspected',
                })
                assert checked.error is None, checked.error
            yield {'type': 'delta', 'text': 'References checked.'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'References across task segments')
        assets = []
        for name in ('earlier.txt', 'selected.txt', 'refinement.txt', 'unrelated.txt'):
            written = client.post(root + '/commands', json={
                'type': 'asset.writeText', 'projectId': pid, 'commandId': str(uuid4()),
                'payload': {'name': name, 'text': name},
            })
            assert written.status_code == 200, written.text
            assert written.json()['status'] == 'applied'
            assets.append(client.get(root + f"/assets/{written.json()['changed'][0]['id']}").json())
        selected = assets[1]
        nodes = [str(uuid4()), str(uuid4())]
        for index, node in enumerate(nodes):
            shown = client.post(root + '/commands', json={
                'type': 'canvas.show', 'projectId': pid, 'commandId': str(uuid4()),
                'payload': {'item': {
                    'id': node, 'projectId': pid, 'kind': 'text', 'title': f'Selected source {index}',
                    'binding': {'role': 'material', 'objectRef': {
                        'assetId': selected['id'], 'revision': selected['revision'],
                        'fingerprint': selected['fingerprint'], 'kind': 'text',
                    }},
                }},
            })
            assert shown.status_code == 200 and shown.json()['status'] == 'applied', shown.text

        earlier_id, task_id, followup_id, unrelated_id = (str(uuid4()) for _ in range(4))
        earlier = frames(client.post(root + '/assistant/turns', json={
            'id': earlier_id, 'runtime': 'default', 'text': 'Earlier discussion', 'assets': [assets[0]['id']],
        }))[-1]
        assert earlier['error'] is None
        conv = ask_turn(client, root, 'Plan around these sources', turn_id=task_id, content=[
            {'type': 'reference', 'nodeId': node, 'assetId': selected['id'], 'fingerprint': selected['fingerprint']}
            for node in reversed(nodes)
        ])
        initial_user = next(item for item in conv['messages'] if item['id'] == task_id)
        initial_refs = tuple(TurnReference.model_validate(ref) for ref in initial_user['turnReferences'])
        assert [str(ref.sourceVersion.id) for ref in initial_refs] == list(reversed(nodes))
        assert [item['id'] for item in initial_user['assets']] == [selected['id']]
        assert runs[-1].turn_references == initial_refs
        assert '\nProject references in chat order: ' + json.dumps(
            [ref.observation() for ref in initial_refs], ensure_ascii=False,
        ) in runs[-1].messages[-1]['content']

        first_answer = submit_answer(client, root, conv['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
        continued = frames(client.post(root + f"/assistant/continuations/{first_answer['continuationId']}"))[-1]
        assert continued['error'] is None
        assert runs[-1].turn_references == initial_refs
        assert runs[-1].earlier_references == runs[0].turn_references

        conv = ask_turn(client, root, 'Refine the same plan', turn_id=followup_id,
                        assets=[assets[2]['id']] if followup_has_reference else [])
        decision = next(item for item in conv['decisions'] if item['turnId'] == followup_id)
        assert decision['taskId'] == task_id
        expected_refs = runs[-1].turn_references if followup_has_reference else initial_refs
        answer = submit_answer(client, root, decision, 'duration', 'options', selectedOptionIds=['8s'])
        followup_continuation_id = answer['continuationId']

        unrelated = frames(client.post(root + '/assistant/turns', json={
            'id': unrelated_id, 'runtime': 'default', 'text': 'Separate discussion', 'assets': [assets[3]['id']],
        }))[-1]
        assert unrelated['error'] is None
        continued = frames(client.post(root + f"/assistant/continuations/{answer['continuationId']}"))[-1]
        assert continued['error'] is None
        nested = next(item for item in continued['conversation']['decisions']
                      if item['turnId'] == answer['continuationId'])
        nested_answer = submit_answer(client, root, nested, 'duration', 'options', selectedOptionIds=['8s'])
        continued = frames(client.post(root + f"/assistant/continuations/{nested_answer['continuationId']}"))[-1]
        assert continued['error'] is None
        task = next(item for item in continued['conversation']['tasks'] if item['taskId'] == task_id)
        completed = frames(client.post(root + f'/assistant/tasks/{task_id}/confirm-plan',
                                       json={'planRevision': task['planRevision']}))[-1]
        assert completed['error'] is None
        assert next(item for item in completed['conversation']['tasks'] if item['taskId'] == task_id)['stage'] == 'completed'
        users = [item for item in completed['conversation']['messages'] if item['role'] == 'user']
        assert [item['id'] for item in users] == [earlier_id, task_id, followup_id, unrelated_id]
        selected_turn_id = followup_id if followup_has_reference else task_id
        expected_earlier = tuple(TurnReference.model_validate(ref) for item in users
                                 if item['id'] != selected_turn_id for ref in item.get('turnReferences', []))
        assert [run.task_stage for run in runs[-3:]] == ['waiting_input', 'resuming', 'executing']
        for run in runs[-3:]:
            assert str(run.task_id) == task_id
            assert run.turn_references == expected_refs
            assert run.earlier_references == expected_earlier
            if run.task_stage != 'executing':
                assert 'Latest user refinement request for this decision:\nRefine the same plan' in run.messages[-1]['content']


@pytest.mark.parametrize('mode', ['shadow', 'auto'])
def test_project_memory_records_assistant_segments(configured_agent, monkeypatch, tmp_path, mode):
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', mode)

    async def stream(runtimes, run):
        emit = ask_stream if run.task_stage == 'planning' else note_stream
        async for event in emit(runtimes, run):
            yield event

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Answer and publication memory')
        directory, _ = _memory_directory(tmp_path, root)
        store = agent.MemoryStore(directory)
        conv = ask_turn(client, root, 'Plan the storyboard')
        cid = conv['conversationId']
        task_id = conv['tasks'][0]['taskId']
        decision, = conv['decisions']
        assert _memory_wait(lambda: len(store.read_journal(cid)[0]) == 1)
        answer = submit_answer(client, root, decision, 'duration', 'options', selectedOptionIds=['8s'])
        resumed = frames(client.post(root + f"/assistant/continuations/{answer['continuationId']}"))[-1]
        assert resumed['error'] is None
        assert _memory_wait(lambda: len(store.read_journal(cid)[0]) == 2)
        done = frames(client.post(root + f'/assistant/tasks/{task_id}/confirm-plan', json={'planRevision': 1}))[-1]
        assert done['error'] is None
        assert _memory_wait(lambda: len(store.read_journal(cid)[0]) == 3)
        messages = client.get(root + '/assistant').json()['messages']
        assert [m['role'] for m in messages] == ['user', 'assistant', 'assistant', 'assistant']
        asset, = client.get(root).json()['assets']
        _, continuation, execution = store.read_journal(cid)[0]
        assert str(continuation.turnId) == answer['continuationId']
        assert continuation.decisionIds == (decision['requestId'],)
        assert str(execution.turnId) == messages[-1]['turnId']
        assert execution.publishedAssets[0]['id'] == asset['id']
        subjects = {r.subject for r in _memory_records(directory).records.values() if r.status == 'active'}
        assert subjects == {f"decision.{decision['requestId']}", f"asset.{asset['id']}"}


@pytest.mark.parametrize('mode', ['shadow', 'auto'])
def test_project_memory_uses_the_task_selection(configured_agent, monkeypatch, tmp_path, mode):
    monkeypatch.setenv('OPENDIRECTOR_MEMORY', mode)
    reads = record_plan_references(monkeypatch)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Task reference memory')
        directory, _ = _memory_directory(tmp_path, root)
        store = agent.MemoryStore(directory)
        a, b, c = (write_script(client, pid, root, name) for name in ('A', 'B', 'C'))
        initial = ask_turn(client, root, 'Inspect', assets=[a])
        cid = initial['conversationId']
        assert _memory_wait(lambda: len(store.read_journal(cid)[0]) == 1)
        ask_turn(client, root, 'Replace the selection', assets=[b, c])
        task, = ask_turn(client, root, 'Keep those files')['tasks']
        done = frames(client.post(root + f"/assistant/tasks/{task['taskId']}/confirm-plan", json={'planRevision': 3}))[-1]
        assert done['error'] is None
        assert _memory_wait(lambda: len(store.read_journal(cid)[0]) == 4)
        entries = {entry.turnId: entry for entry in store.read_journal(cid)[0]}
        for run, _ in reads[-2:]:
            assert [ref['asset']['assetId'] for ref in entries[run.turn_id].refs] == [b, c]
            content = run.messages[-1]['content']
            assert ('<memory ' in content) == (mode == 'auto')
            if mode == 'auto':
                prefix = content.split('</memory>')[0]
                assert '[references]' in prefix and b in prefix and c in prefix and a not in prefix


def record_plan_references(monkeypatch, question_turn_id=None):
    reads = []

    async def stream(runtimes, run):
        gateway = ToolGateway(runtimes.business, run)
        try:
            default = await gateway.call('summary', 'read_project', {})
            assert default.error is None, default.error
            reads.append((run, default.value.get('turnReferences', [])))
            if run.earlier_references:
                history = await gateway.call('history', 'read_project', {
                    'referenceIds': [str(ref.id) for ref in run.earlier_references],
                })
                assert history.error is None, history.error
                assert history.value['turnReferences'] == [ref.observation() for ref in run.earlier_references]
            if str(run.turn_id) == question_turn_id:
                yield await ask_event(gateway, 'ask-duration')
            elif run.task_stage in ('planning', 'resuming'):
                saved = await gateway.call('plan', 'update_plan', {
                    'summary': 'Inspect selected files', 'steps': [{'content': 'Inspect', 'kind': 'inspection'}],
                })
                assert saved.error is None, saved.error
                yield {'type': 'task', 'task': saved.value['task']}
            elif run.task_stage == 'executing':
                step = run.current_plan['steps'][0]
                result = await gateway.call(f"cli:{step['operationId']}", 'complete_step', {
                    'stepId': step['id'], 'summary': 'Inspected',
                })
                assert result.error is None, result.error
            yield {'type': 'delta', 'text': 'Done'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    return reads


@pytest.mark.parametrize(('initial_file', 'ask_again'), [(True, True), (False, False)])
def test_text_refinements_keep_latest_task_reference_group(configured_agent, monkeypatch, initial_file, ask_again):
    final_id = str(uuid4())
    reads = record_plan_references(monkeypatch, final_id if ask_again else None)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Text refinements')
        assets = []
        for name in ('original.txt', 'first.txt', 'second.txt', 'unrelated.txt'):
            written = client.post(root + '/commands', json={
                'type': 'asset.writeText', 'projectId': pid, 'commandId': str(uuid4()),
                'payload': {'name': name, 'text': name},
            })
            assert written.status_code == 200 and written.json()['status'] == 'applied', written.text
            assets.append(written.json()['changed'][0]['id'])

        task_id = str(uuid4())
        ask_turn(client, root, 'Start a plan', turn_id=task_id, assets=assets[:1] if initial_file else [])
        ask_turn(client, root, 'Replace the selection', assets=assets[1:3])
        expected = reads[-1][0].turn_references
        assert [str(ref.asset.assetId) for ref in expected] == assets[1:3]
        unrelated = frames(client.post(root + '/assistant/turns', json={
            'id': str(uuid4()), 'runtime': 'default', 'text': 'Separate discussion', 'assets': assets[3:],
        }))[-1]
        assert unrelated['error'] is None
        earlier = reads[0][0].turn_references + reads[-1][0].turn_references
        ask_turn(client, root, 'Keep those files and shorten the plan')
        final_text = 'Keep the same files and use a slower pace'
        conv = ask_turn(client, root, final_text, turn_id=final_id)
        if ask_again:
            decision = next(item for item in conv['decisions'] if item['turnId'] == final_id)
            assert [v['id'] for v in decision['relatedVersions'] if v['objectType'] == 'asset'] == assets[1:3]
            answer = submit_answer(client, root, decision, 'duration', 'options', selectedOptionIds=['8s'])
            continued = frames(client.post(root + f"/assistant/continuations/{answer['continuationId']}"))[-1]
            assert continued['error'] is None
            conv = continued['conversation']
            assert 'Latest user refinement request for this decision:\n' + final_text in reads[-1][0].messages[-1]['content']
        task = next(item for item in conv['tasks'] if item['taskId'] == task_id)
        completed = frames(client.post(root + f'/assistant/tasks/{task_id}/confirm-plan',
                                       json={'planRevision': task['planRevision']}))[-1]
        assert completed['error'] is None
        assert next(item for item in completed['conversation']['tasks'] if item['taskId'] == task_id)['stage'] == 'completed'
        assert len(reads[3:]) == (4 if ask_again else 3)
        for run, references in reads[3:]:
            assert str(run.task_id) == task_id
            assert references == [ref.observation() for ref in expected]
            assert run.earlier_references == earlier
            latest = run.messages[-1]['content']
            assert all(asset in latest for asset in assets[1:3])
            assert assets[0] not in latest and assets[3] not in latest


@pytest.mark.parametrize(('endpoint', 'mode', 'prior_status'), [
    ('turns', 'ask', 'waiting_input'), ('turns', 'auto', 'answer_saved'),
    ('messages', 'auto', 'waiting_input'), ('messages', 'ask', 'answer_saved'),
    ('turns', 'ask', 'resuming'),
])
def test_revision_retires_stopped_question_after_publication(configured_agent, monkeypatch, endpoint, mode, prior_status):
    waiting = threading.Event()
    calls = []
    original, replacement = str(uuid4()), str(uuid4())

    async def stream(runtimes, run):
        calls.append((str(run.turn_id), str(run.task_id), run.current_plan))
        if run.mode == 'ask':
            async for event in ask_stream(runtimes, run, plan='Draft'):
                yield event
        else:
            yield {'type': 'delta', 'text': 'Done'}
        if str(run.turn_id) == original:
            waiting.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    headers = session_headers()
    with TestClient(create_app(configured_agent), headers=headers) as client:
        pid, root = open_project(client, 'Replace a pending question')
        path = root + '/assistant'
        with ThreadPoolExecutor() as pool:
            response = pool.submit(client.post, path + '/turns', json={'id': original, 'mode': 'ask', 'text': 'Old'})
            try:
                assert waiting.wait(5)
            finally:
                client.post(path + f'/turns/{original}/stop')
            stopped = frames(response.result(timeout=10))[-1]['conversation']
        assert stopped['messages'][-1]['status'] == 'stopped'
        question, = stopped['decisions']
        answer_url = path + f"/decisions/{question['requestId']}/answers"
        payload = {'answers': [{'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['8s']}]}
        revision = {'id': replacement, 'mode': mode, 'text': 'New', 'revisionOf': original}
        stale = client.post(path + '/' + endpoint, json={**revision, 'expectedRevision': stopped['revision'] + 1})
        if endpoint == 'turns':
            assert frames(stale)[-1]['error']
        else:
            assert stale.status_code == 409
        assert client.get(path).json()['decisions'] == [question]

        def fail_write(*args):
            raise ProjectError('Injected conversation write failure', 409)

        with monkeypatch.context() as patch:
            patch.setattr(disk_store, 'staged_json', fail_write)
            failed = client.post(path + '/' + endpoint, json=revision)
            if endpoint == 'turns':
                assert frames(failed)[-1]['error']
            else:
                assert failed.status_code == 409
        assert client.get(path).json()['decisions'] == [question]
        if prior_status != 'waiting_input':
            saved = client.post(answer_url, json=payload)
            assert saved.status_code == 200
            question = saved.json()['decision']
    if prior_status == 'resuming':
        store = DecisionStore(CreationProjects(LocalProjects(configured_agent.repository)))
        store.claim_continuation(UUID(pid), headers['X-OpenDirector-Session'], question['continuationId'])
    with TestClient(create_app(LocalProjects(configured_agent.repository)), headers=headers) as client:
        revised = frames(client.post(path + '/' + endpoint, json={**revision, 'expectedRevision': stopped['revision']}))
        assert revised[-1]['error'] is None
        assert revised[0]['conversation']['decisions'][0] == {**question, 'status': 'invalidated'}

    with TestClient(create_app(LocalProjects(configured_agent.repository)), headers=headers) as client:
        reopened = client.get(path).json()
        assert reopened['decisions'][0] == {**question, 'status': 'invalidated'}
        old = next(task for task in reopened['tasks'] if task['taskId'] == original)
        assert old['stage'] == 'interrupted' and old['activeDecisionId'] is None and old['pendingContinuationId'] is None
        rejected = client.post(answer_url, json=payload)
        assert rejected.status_code == 409 and rejected.json()['code'] == 'decision_version_invalidated'
        if prior_status != 'waiting_input':
            rejected = client.post(path + f"/continuations/{question['continuationId']}")
            assert rejected.status_code == 409 and rejected.json()['code'] == 'decision_version_invalidated'
        if mode == 'ask':
            new = reopened['decisions'][1]
            assert new['turnId'] == replacement and new['status'] == 'waiting_input'
            assert client.post(path + f"/decisions/{new['requestId']}/answers", json=payload).status_code == 200
        assert calls == [(original, original, None), (replacement, replacement, None)]
        if mode == 'auto':
            followup = str(uuid4())
            ask_turn(client, root, 'Unrelated request', turn_id=followup)
            assert calls[-1] == (followup, followup, None)


def test_revised_stopped_ask_starts_a_new_task_without_superseded_context(configured_agent, monkeypatch):
    original_id, revised_id = str(uuid4()), str(uuid4())
    stoppable = threading.Event()
    runs = []

    async def stream(runtimes, run):
        runs.append(run)
        gateway = ToolGateway(runtimes.business, run)
        try:
            if str(run.turn_id) == original_id:
                saved = await gateway.call('old-plan', 'update_plan', {
                    'summary': 'OLD-PLAN', 'steps': [{'content': 'Old inspection', 'kind': 'inspection'}],
                })
                assert saved.error is None, saved.error
                yield {'type': 'task', 'task': saved.value['task']}
                yield {'type': 'sources', 'sources': [
                    {'id': 'turn1search0', 'url': 'https://example.test/old', 'title': 'OLD-SOURCE'},
                ]}
                yield {'type': 'delta', 'text': 'OLD-REPLY'}
                stoppable.set()
                await asyncio.Event().wait()
            elif run.task_stage == 'planning':
                assert str(run.task_id) == revised_id
                assert run.current_plan is None
                yield await ask_event(gateway, 'new-question')
            elif run.task_stage == 'resuming':
                saved = await gateway.call('new-plan', 'update_plan', {
                    'summary': 'Revised plan', 'steps': [{'content': 'Inspect new reference', 'kind': 'inspection'}],
                })
                assert saved.error is None, saved.error
                yield {'type': 'task', 'task': saved.value['task']}
            elif run.task_stage == 'executing':
                step = run.current_plan['steps'][0]
                result = await gateway.call(f"cli:{step['operationId']}", 'complete_step', {
                    'stepId': step['id'], 'summary': 'Inspected',
                })
                assert result.error is None, result.error
            yield {'type': 'delta', 'text': 'Done.\ue200cite\ue202turn1search0\ue201'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Revise stopped Ask')
        asset_ids = []
        for name in ('earlier.txt', 'OLD-ATTACHMENT.txt', 'revised.txt'):
            written = client.post(root + '/commands', json={
                'type': 'asset.writeText', 'projectId': pid, 'commandId': str(uuid4()),
                'payload': {'name': name, 'text': name},
            })
            assert written.status_code == 200 and written.json()['status'] == 'applied', written.text
            asset_ids.append(written.json()['changed'][0]['id'])
        earlier = frames(client.post(root + '/assistant/turns', json={
            'id': str(uuid4()), 'runtime': 'default', 'text': 'Surviving discussion', 'assets': [asset_ids[0]],
        }))[-1]
        assert earlier['error'] is None
        with ThreadPoolExecutor(max_workers=1) as pool:
            original = pool.submit(client.post, root + '/assistant/turns', json={
                'id': original_id, 'runtime': 'default', 'mode': 'ask',
                'text': 'OLD-REQUEST', 'assets': [asset_ids[1]],
            })
            try:
                assert stoppable.wait(10), 'the first plan did not reach its stop point'
            finally:
                assert client.post(root + f'/assistant/turns/{original_id}/stop').status_code == 200
            stopped = frames(original.result(timeout=10))[-1]['conversation']
        assert stopped['messages'][-1]['status'] == 'stopped'
        assert stopped['tasks'][0]['planRevision'] == 1

        revised = ask_turn(client, root, 'Revised request', turn_id=revised_id,
                           revisionOf=original_id, expectedRevision=stopped['revision'], assets=[asset_ids[2]])
        assert revised['revision'] == stopped['revision'] + 1
        assert revised['messages'][-2]['revisionOf'] == original_id
        new_task = next(task for task in revised['tasks'] if task['taskId'] == revised_id)
        assert new_task['planRevision'] == 0
        decision = next(item for item in revised['decisions'] if item['taskId'] == revised_id)
        answer = submit_answer(client, root, decision, 'duration', 'options', selectedOptionIds=['8s'])
        continued = frames(client.post(root + f"/assistant/continuations/{answer['continuationId']}"))[-1]
        assert continued['error'] is None
        assert continued['conversation']['revision'] == revised['revision'] + 1
        confirmed_url = root + f'/assistant/tasks/{revised_id}/confirm-plan'
        completed = frames(client.post(confirmed_url, json={'planRevision': 1}))[-1]
        assert completed['error'] is None
        assert completed['conversation']['revision'] == continued['conversation']['revision'] + 1
        replay = frames(client.post(confirmed_url, json={'planRevision': 1}))[-1]
        assert replay['conversation']['revision'] == completed['conversation']['revision']
        for run in runs[2:]:
            assert str(run.task_id) == revised_id
            assert 'OLD-' not in json.dumps(run.messages)
            assert [str(ref.asset.assetId) for ref in run.turn_references] == [asset_ids[2]]
            assert [str(ref.asset.assetId) for ref in run.earlier_references] == [asset_ids[0]]
        assert len(runs[2:]) == 3
        messages = completed['conversation']['messages']
        assert any(item['id'] == original_id for item in messages)
        assert all(not item.get('sources') for item in messages if item.get('taskId') == revised_id)


@pytest.mark.parametrize(('runtime', 'mode', 'plan_only', 'expected_code'), [
    ('default', 'auto', False, None),
    ('claude', 'auto', False, None),
    ('antigravity', 'auto', False, None),
    ('opencode', 'ask', False, 'plan_confirmation_required'),
    ('claude', 'ask', False, 'plan_confirmation_required'),
    ('default', 'auto', True, 'plan_confirmation_required'),
    ('default', 'ask', False, 'plan_confirmation_required'),
])
def test_only_explicit_planning_locks_writes(fake_default_agent, monkeypatch, runtime, mode, plan_only, expected_code):
    async def stream(runtimes, run):
        gateway = ToolGateway(runtimes.business, run)
        try:
            saved = await gateway.call('save-plan', 'update_plan', {
                'summary': 'Write storyboard notes', 'steps': ['Save notes.md'],
            })
            assert saved.error is None, saved.error
            yield {'type': 'task', 'task': saved.value['task']}
            outcome = await gateway.call('write-probe', 'execute_command', {
                'type': 'asset.writeText', 'payload': {'name': 'notes.md', 'text': 'Storyboard notes'},
            })
            yield {**outcome.event('execute_command'), 'id': 'write-probe'}
            yield {'type': 'delta', 'text': '整理分镜笔记。'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Explicit planning')
        response = client.post(root + '/assistant/turns', json={
            'id': str(uuid4()), 'runtime': runtime, 'mode': mode, 'planOnly': plan_only,
            'text': '先把分镜笔记写入工程，但先不要生成视频。',
        })
        assert response.status_code == 200
        events = frames(response)
        task = next(event['task'] for event in events if event['type'] == 'task')
        assert task['stage'] == ('waiting_confirmation' if expected_code else 'running')
        assert task['confirmedPlanRevision'] is None
        operation = next(event for event in events if event['type'] == 'tool')
        assert operation.get('code') == expected_code
        persisted = client.get(root + '/assistant').json()['tasks'][0]
        assert persisted == events[-1]['conversation']['tasks'][0]
        assert persisted['planRevision'] == 1 and persisted['planOnly'] == plan_only
        assert persisted['stage'] == ('waiting_confirmation' if expected_code else 'completed')
        assets = client.get(root).json()['assets']
        assert [asset['name'] for asset in assets] == ([] if expected_code else ['notes.md'])


def test_decisions_replay_conflict_version_invalidation_and_draft_isolation(fake_default_agent):
    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Decision Flow')

        bad_mode = client.post(root + '/assistant/turns', json={
            'id': str(uuid4()),
            'runtime': 'jiuwenswarm',
            'mode': 'ask',
            'text': '帮我做个视频计划',
        })
        assert bad_mode.status_code == 409 and bad_mode.json()['code'] == 'ask_mode_runtime_unsupported'

        asset_res = client.post(root + '/commands', json={
            'type': 'asset.writeText',
            'projectId': pid,
            'commandId': str(uuid4()),
            'payload': {'name': 'brief.md', 'text': 'Initial brief'},
        }).json()
        ref_asset_id = asset_res['changed'][0]['id']
        unrelated_item_id = str(uuid4())
        assert client.post(root + '/commands', json={
            'type': 'canvas.show',
            'projectId': pid,
            'commandId': str(uuid4()),
            'payload': {
                'item': {
                    'id': unrelated_item_id,
                    'projectId': pid,
                    'kind': 'text',
                    'title': 'Unrelated note',
                    'position': {'x': 10, 'y': 20},
                    'binding': {'role': 'empty'},
                }
            },
        }).status_code == 200

        conv = ask_turn(client, root, '根据参考定制宣传片方案', assets=[ref_asset_id])
        assert conv['messages'][-1]['status'] == 'complete'
        assert len(conv['decisions']) == 1
        decision = conv['decisions'][0]
        request_id = decision['requestId']
        assert decision['status'] == 'waiting_input'
        assert decision['questions'][0]['options'][0]['label'] == '8 秒'

        assert client.put(root + '/assistant/draft', json={
            'conversationId': conv['conversationId'],
            'draft': '用户未发送的普通聊天草稿',
            'skills': ['character-replacement'],
            'runtime': 'default',
        }).status_code == 200

        assert client.post(root + '/commands', json={
            'type': 'canvas.move',
            'projectId': pid,
            'commandId': str(uuid4()),
            'payload': {'items': [{'itemId': unrelated_item_id, 'position': {'x': 300, 'y': 400}}]},
            'expectedVersions': [{'objectType': 'canvas_item', 'id': unrelated_item_id, 'revision': 1}],
        }).status_code == 200
        assert read_decision(client, root, request_id)['status'] == 'waiting_input'

        mixed = client.post(root + f'/assistant/decisions/{request_id}/answers', json={
            'answers': [{'questionId': 'duration', 'source': 'custom', 'selectedOptionIds': ['8s'], 'customText': '12 秒，最后留 3 秒空镜'}]
        })
        assert mixed.status_code == 422

        custom_payload = {
            'answers': [{'questionId': 'duration', 'source': 'custom', 'selectedOptionIds': [], 'customText': '12 秒，最后留 3 秒空镜'}]
        }
        ans1 = client.post(root + f'/assistant/decisions/{request_id}/answers', json=custom_payload)
        assert ans1.status_code == 200, ans1.text
        body1 = ans1.json()
        assert (body1['replayed'], body1['status']) == (False, 'answer_saved')
        assert body1['task']['conversationId'] == body1['decision']['conversationId']
        assert 'conversation' not in body1
        continuation_id = body1['continuationId']

        ans_replay = client.post(root + f'/assistant/decisions/{request_id}/answers', json=custom_payload)
        assert ans_replay.status_code == 200
        assert (ans_replay.json()['replayed'], ans_replay.json()['continuationId']) == (True, continuation_id)

        conflict = client.post(root + f'/assistant/decisions/{request_id}/answers', json={
            'answers': [{'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['15s']}]
        })
        assert conflict.status_code == 409
        assert read_decision(client, root, request_id)['answers'][0]['customText'] == '12 秒，最后留 3 秒空镜'

        current_conv = client.get(root + '/assistant').json()
        assert current_conv['draft'] == '用户未发送的普通聊天草稿'
        assert current_conv['skills'] == ['character-replacement']


def test_ask_refinement_preserves_plan_only(configured_agent, monkeypatch):
    stages = []

    async def stream(runtimes, run):
        stages.append(run.task_stage)
        gateway = ToolGateway(runtimes.business, run)
        try:
            draft = {'summary': 'New title', 'steps': ['Write script']}
            if not run.current_plan:
                draft.update(summary='Original title', planOnly=True)
            saved = await gateway.call('save-plan', 'update_plan', draft)
            assert saved.error is None, saved.error
            yield {'type': 'task', 'task': saved.value['task']}
            yield {'type': 'delta', 'text': 'Saved'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Plan only')
        original, = ask_turn(client, root, 'Plan only')['tasks']
        revised, = ask_turn(client, root, 'Change the title')['tasks']
        assert revised['taskId'] == original['taskId'] and revised['planRevision'] == 2
        assert revised['planOnly']
        confirmation = client.post(root + f"/assistant/tasks/{revised['taskId']}/confirm-plan", json={
            'planRevision': revised['planRevision'],
        })
        assert confirmation.status_code == 409 and confirmation.json()['code'] == 'plan_confirmation_required'
        assert stages == ['planning', 'planning']


def write_script(client, pid, root, name='script'):
    written = client.post(root + '/commands', json={
        'type': 'asset.writeText',
        'projectId': pid,
        'commandId': str(uuid4()),
        'payload': {'name': f'{name}.md', 'text': 'v1'},
    }).json()
    return written['changed'][0]['id']


def rename_script(client, pid, root, asset):
    assert client.post(root + '/commands', json={
        'type': 'asset.updateMetadata', 'projectId': pid, 'commandId': str(uuid4()),
        'payload': {'assetId': asset, 'name': 'renamed.md'},
        'expectedVersions': [{'objectType': 'asset', 'id': asset, 'revision': 1}],
    }).json()['status'] == 'applied'


def delete_script(client, pid, root, asset_id):
    snapshot = client.get(root).json()
    asset_obj = next(a for a in snapshot['assets'] if a['id'] == asset_id)
    preview = client.post(root + '/asset-delete-preview', json={'assetIds': [asset_id], 'clearHistory': False}).json()
    assert client.post(root + '/commands', json={
        'type': 'asset.delete',
        'projectId': pid,
        'commandId': str(uuid4()),
        'payload': {'assetIds': [asset_id], 'clearHistory': False},
        'expectedVersions': [{'objectType': 'asset', 'id': asset_id, 'revision': asset_obj['revision']}],
        'expectedPreview': preview['fingerprint'],
    }).status_code == 200


@pytest.mark.parametrize('action', ['confirm-plan', 'adjust-plan'])
@pytest.mark.parametrize('removed', [None, 'original', 'current', 'unused'])
def test_plan_actions_use_latest_selection(configured_agent, monkeypatch, action, removed):
    reads = record_plan_references(monkeypatch)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Replace plan input')
        assets = {name: write_script(client, pid, root, name) for name in ('original', 'current', 'unused')}
        first, = ask_turn(client, root, 'Inspect A', assets=[assets['original']])['tasks']
        ask_turn(client, root, 'Use only B instead', assets=[assets['current']])
        task, = ask_turn(client, root, 'Keep the selection and shorten the plan')['tasks']
        assert task['taskId'] == first['taskId'] and task['planRevision'] == 3
        if removed:
            delete_script(client, pid, root, assets[removed])
        path = root + f"/assistant/tasks/{task['taskId']}/"
        monkeypatch.setenv('OPENDIRECTOR_CONTEXT_BUDGET_BYTES', '4200')
        result = client.post(path + action, json={'planRevision': 3})
        if removed == 'current':
            assert result.status_code == 409 and result.json()['code'] == 'plan_revision_stale'
            assert len(reads) == 3
            return
        assert result.status_code == 200, result.text
        if action == 'adjust-plan':
            assert result.json()['task']['planRevision'] == 4
            result = client.post(path + 'confirm-plan', json={'planRevision': 4})
        completed = frames(result)[-1]
        assert completed['error'] is None
        assert completed['conversation']['tasks'][0]['stage'] == 'completed'
        run, references = reads[-1]
        assert run.task_stage == 'executing'
        assert [str(ref.asset.assetId) for ref in run.turn_references] == [assets['current']]
        assert run.rebuild_native_context
        assert assets['current'] in run.messages[-1]['content']
        assert assets['original'] not in run.messages[-1]['content']
        assert references == [ref.observation() for ref in run.turn_references]
        if removed is None:
            assert run.earlier_references == reads[0][0].turn_references


@pytest.mark.parametrize(('kind', 'selection', 'retain'), [
    ('inspection', 'replace', None),
    ('read', 'reorder', None),
    ('read', 'expand', None),
    ('write', 'replace', False),
    ('write', 'deleted', True),
    ('write', 'deleted', False),
    ('write', 'reorder', True),
    ('write', 'same', None),
    ('inspection', 'same', None),
    ('inspection', 'rename', None),
    ('write', 'rename-before-pause', True),
])
def test_plan_receipts_follow_selected_inputs(configured_agent, monkeypatch, kind, selection, retain):
    processed, failures = [], []

    async def stream(runtimes, run):
        gateway = ToolGateway(runtimes.business, run)
        try:
            if run.task_stage == 'planning':
                saved = await gateway.call('plan', 'update_plan', {
                    'summary': 'Process selected files', 'steps': [{'content': 'Process first file', 'kind': kind}],
                })
                if saved.error:
                    failures.append(saved.value['code'])
                else:
                    yield {'type': 'task', 'task': saved.value['task']}
            else:
                step, = run.current_plan['steps']
                if step['status'] != 'completed':
                    name = run.turn_references[0].name
                    processed.append(name)
                    call = f"cli:{step['operationId']}"
                    if kind == 'write':
                        result = await gateway.call(call, 'execute_command', {
                            'type': 'asset.writeText', 'payload': {'name': f'out-{name}', 'text': name},
                        })
                    elif kind == 'read':
                        result = await gateway.call(call, 'read_project', {})
                        assert result.value['turnReferences'] == [ref.observation() for ref in run.turn_references]
                    else:
                        result = await gateway.call(call, 'complete_step', {'stepId': step['id'], 'summary': name})
                    assert result.error is None, result.error
                    if len(processed) == 1:
                        if selection == 'rename-before-pause':
                            await asyncio.to_thread(rename_script, client, pid, root, a)
                        yield await ask_event(gateway, 'duration')
            yield {'type': 'delta', 'text': 'Check the selected files.'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Receipt inputs')
        a, b = (write_script(client, pid, root, name) for name in ('a', 'b'))
        initial = [a] if selection in {'replace', 'deleted', 'expand'} else [a, b]
        replacement = {'replace': [b], 'deleted': [b], 'reorder': [b, a], 'expand': [a, b], 'same': initial}.get(selection, [])
        task, = ask_turn(client, root, 'Process the first file', assets=initial)['tasks']
        path = root + f"/assistant/tasks/{task['taskId']}"
        confirm = path + '/confirm-plan'
        first = frames(client.post(confirm, json={'planRevision': 1}))[-1]
        paused, = first['conversation']['tasks']
        assert paused['stage'] == 'waiting_input'
        original, = paused['acceptedReceipts']
        assert paused['plan']['steps'][0]['operationId'] == original['commandId']
        if selection == 'deleted':
            delete_script(client, pid, root, a)
            if retain:
                assert client.get(root + '/assistant').json()['decisions'][0]['status'] == 'invalidated'
        if selection == 'rename':
            rename_script(client, pid, root, a)
        task, = ask_turn(client, root, 'Use this selection instead', assets=replacement)['tasks']
        if retain is not None:
            task, = ask_turn(client, root, 'Use the same steps')['tasks']
            assert failures == ['plan_step_reexecution_required'] * 2
            assert task['stage'] == 'planning' and task['planRevision'] == paused['planRevision']
            assert client.post(confirm, json={'planRevision': task['planRevision']}).status_code == 409
            changed = client.post(path + '/adjust-plan', json={
                'planRevision': task['planRevision'], 'expectedTurnId': task['latestTurnId'],
                'retainStepIds': ['step-1'] if retain else [],
            })
            assert changed.status_code == 200, changed.text
            task = changed.json()['task']
        else:
            assert not failures
        reuse = selection == 'same' or retain
        assert task['stage'] == 'waiting_confirmation'
        assert task['plan']['steps'][0]['status'] == ('completed' if reuse else 'pending')
        for _ in range(2):
            end = frames(client.post(confirm, json={'planRevision': task['planRevision']}))[-1]
            assert end['error'] is None
        saved, = client.get(root + '/assistant').json()['tasks']
        assert saved['stage'] == 'completed' and not saved['pendingWrites']
        assert saved['acceptedReceipts'][0] == original
        assert len(saved['acceptedReceipts']) == (1 if reuse else 2)
        assert saved['plan']['steps'][0]['operationId'] == saved['acceptedReceipts'][-1]['commandId']
        assert processed == (['a.md'] if reuse else ['a.md', 'a.md' if selection in {'expand', 'rename'} else 'b.md'])
        if kind == 'write':
            names = {asset['name'] for asset in client.get(root).json()['assets']}
            inputs = {'b.md'} if selection == 'deleted' else {'renamed.md' if selection == 'rename-before-pause' else 'a.md', 'b.md'}
            assert names == inputs | {f'out-{name}' for name in processed}


def assert_invalid_refinement(client, root):
    result = client.post(root + '/assistant/turns', json={
        'id': str(uuid4()), 'runtime': 'default', 'mode': 'ask', 'text': 'Shorten the plan',
    })
    end = frames(result)[-1]
    assert end['error'] and end['conversation']['messages'][-1]['errorCode'] == 'reference_invalid'


@pytest.mark.parametrize('removed', ['current', 'unused', 'after_interruption'])
def test_ask_refinement_rechecks_latest_selection(configured_agent, monkeypatch, removed):
    reads = record_plan_references(monkeypatch)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Refine a replaced selection')
        assets = {name: write_script(client, pid, root, name) for name in ('original', 'current', 'unused')}
        ask_turn(client, root, 'Inspect A', assets=[assets['original']])
        task, = ask_turn(client, root, 'Use B instead', assets=[assets['current']])['tasks']
        assert task['stage'] == 'waiting_confirmation' and task['planRevision'] == 2
        if removed == 'after_interruption':
            async def interrupt(runtimes, run):
                await run.on_dispatched()
                yield {'type': 'delta', 'text': 'Preparing'}
                raise RuntimeError('Interrupted refinement')

            with monkeypatch.context() as patch:
                patch.setattr(agent.AgentRuntimes, 'stream', interrupt)
                failed = client.post(root + '/assistant/turns', json={
                    'id': str(uuid4()), 'runtime': 'default', 'mode': 'ask', 'text': 'Shorten the clip',
                })
                assert frames(failed)[-1]['conversation']['tasks'][0]['stage'] == 'interrupted'
            removed = 'current'
        delete_script(client, pid, root, assets[removed])
        if removed == 'current':
            for language, text in [('zh-CN', '请重新选择此引用'), ('en-US', 'Select it again')]:
                assert_invalid_refinement(client, root)
                localized = client.get(root + '/assistant', headers={'Accept-Language': language}).json()
                assert text in localized['messages'][-1]['error']
                saved, = localized['tasks']
                assert saved['planRevision'] == 2 and not saved['acceptedReceipts']
                assert len(reads) == 2
            path = root + f"/assistant/tasks/{task['taskId']}/confirm-plan"
            assert client.post(path, json={'planRevision': 2}).status_code == 409
            expected = assets['original']
            revised, = ask_turn(client, root, 'Use A again', assets=[expected])['tasks']
        else:
            expected = assets['current']
            revised, = ask_turn(client, root, 'Shorten the plan')['tasks']
        assert revised['taskId'] == task['taskId'] and revised['planRevision'] == 3
        assert len(reads) == 3
        run, references = reads[-1]
        assert [str(ref.asset.assetId) for ref in run.turn_references] == [expected]
        assert references == [ref.observation() for ref in run.turn_references]


@pytest.mark.parametrize(('refinement', 'plan_only'), [(False, False), (True, False), (False, True)])
@pytest.mark.parametrize('unrelated', [False, True])
def test_planning_rechecks_inputs_before_dispatch(configured_agent, monkeypatch, refinement, plan_only, unrelated):
    reads = record_plan_references(monkeypatch)
    stream_plan = agent.AgentRuntimes.stream
    dispatched = []
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Check Ask inputs at dispatch')
        source = write_script(client, pid, root)
        removed = write_script(client, pid, root, 'other') if unrelated else source
        if refinement:
            ask_turn(client, root, 'Inspect script', assets=[source])

        async def stream(runtimes, run):
            await asyncio.to_thread(delete_script, client, pid, root, removed)
            if run.on_dispatched:
                await run.on_dispatched()
            dispatched.append(run.turn_id)
            async for event in stream_plan(runtimes, run):
                yield event

        monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
        result = client.post(root + '/assistant/turns', json={
            'id': str(uuid4()), 'runtime': 'default', 'mode': 'auto' if plan_only else 'ask', 'planOnly': plan_only,
            'text': 'Shorten the plan' if refinement else 'Inspect script',
            'assets': [] if refinement else [source],
        })
        end = frames(result)[-1]
        if unrelated:
            assert end['error'] is None and len(dispatched) == 1
            assert [str(ref.asset.assetId) for ref in reads[-1][0].turn_references] == [source]
            return
        assert end['error'] and end['conversation']['messages'][-1]['errorCode'] == 'reference_invalid'
        assert not dispatched
        saved, = client.get(root + '/assistant').json()['tasks']
        assert not saved['acceptedReceipts'] and saved['confirmedPlanRevision'] is None
        if refinement:
            monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream_plan)
            assert_invalid_refinement(client, root)
            assert len(reads) == 1
            path = root + f"/assistant/tasks/{saved['taskId']}/confirm-plan"
            assert client.post(path, json={'planRevision': 1}).status_code == 409
            assert not dispatched


@pytest.mark.parametrize('segment', ['planning', 'resuming', 'plan_only'])
@pytest.mark.parametrize('unrelated', [False, True])
def test_plan_save_rechecks_inputs_after_dispatch(configured_agent, monkeypatch, segment, unrelated):
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Remove input during inference')
        source, other = (write_script(client, pid, root, name) for name in ('source', 'other'))
        api = root + '/assistant'
        if segment != 'plan_only':
            record_plan_references(monkeypatch)
            ask_turn(client, root, 'Plan the clip', assets=[source])
        if segment == 'resuming':
            monkeypatch.setattr(agent.AgentRuntimes, 'stream', ask_stream)
            question, = ask_turn(client, root, 'Shorten the clip')['decisions']
            answer = submit_answer(client, root, question, 'duration', 'options', selectedOptionIds=['8s'])

        results = []

        async def stream(runtimes, run):
            await run.on_dispatched()
            await asyncio.to_thread(delete_script, client, pid, root, other if unrelated else source)
            if segment != 'plan_only':
                gateway = ToolGateway(runtimes.business, run)
                try:
                    result = await gateway.call('plan', 'update_plan', {'summary': 'Eight seconds', 'steps': ['Write']})
                    results.append(result.value.get('code'))
                finally:
                    await gateway.close()
            yield {'type': 'delta', 'text': 'Eight seconds'}

        monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
        if segment == 'resuming':
            response = client.post(api + '/continuations/' + answer['continuationId'])
        else:
            fields = {'mode': 'auto', 'planOnly': True, 'assets': [source]} if segment == 'plan_only' else {'mode': 'ask'}
            response = client.post(api + '/turns', json={
                'id': str(uuid4()), 'runtime': 'default', 'text': 'Make it 8 seconds', **fields,
            })
        end = frames(response)[-1]
        saved = client.get(api).json()
        task, = saved['tasks']
        if segment == 'plan_only':
            assert saved['messages'][-1].get('errorCode') == (None if unrelated else 'reference_invalid')
        else:
            assert results == [None if unrelated else 'reference_invalid']
        assert task['planRevision'] == int(segment != 'plan_only') + int(unrelated)
        assert not task['pendingWrites'] and not task['acceptedReceipts']
        if unrelated:
            assert end['error'] is None and task['stage'] == 'waiting_confirmation'
        else:
            assert task['stage'] == 'interrupted' and task['errorCode'] == 'reference_invalid'
            if segment == 'resuming':
                assert saved['decisions'][0]['status'] == 'invalidated'
            if segment != 'plan_only':
                record_plan_references(monkeypatch)
                revised, = ask_turn(client, root, 'Use the other file', assets=[other])['tasks']
                assert revised['taskId'] == task['taskId'] and revised['stage'] == 'waiting_confirmation'


@pytest.mark.parametrize('read_first', [False, True])
def test_ask_skips_plan_with_deleted_reference(fake_default_agent, monkeypatch, read_first):
    async def stream_with_plan(runtimes, run):
        async for event in ask_stream(runtimes, run, plan='Follow script'):
            yield event

    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Deleted plan reference')
        asset_id = write_script(client, pid, root)
        with monkeypatch.context() as patch:
            patch.setattr(agent.AgentRuntimes, 'stream', stream_with_plan)
            decision, = ask_turn(client, root, 'Follow script', assets=[asset_id])['decisions']
        delete_script(client, pid, root, asset_id)
        if read_first:
            assert read_decision(client, root, decision['requestId'])['status'] == 'invalidated'
        fresh = ask_turn(client, root, 'Start another task')
        assert read_decision(client, root, decision['requestId'])['status'] == 'invalidated'
        pending, = [d for d in fresh['decisions'] if d['status'] == 'waiting_input']
        assert pending['taskId'] != decision['taskId']


@pytest.mark.parametrize('next_mode', [None, 'ask', 'auto'])
def test_version_invalidation_when_referenced_asset_changes(fake_default_agent, monkeypatch, next_mode):
    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Invalidation')
        asset_id = write_script(client, pid, root)
        conv = ask_turn(client, root, '规划时长', assets=[asset_id])
        decision = conv['decisions'][0]
        request_id = decision['requestId']
        answer = '43 秒，结尾淡出'
        if next_mode:
            saved = submit_answer(client, root, decision, 'duration', 'custom', customText=answer)

        delete_script(client, pid, root, asset_id)
        runs = []

        async def stream(self, run):
            runs.append(run)
            yield {'type': 'delta', 'text': 'OK'}

        monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
        hub = client.app.state.event_hub
        sub = client.portal.call(hub.subscribe, pid)
        if next_mode:
            stale = client.post(root + f"/assistant/continuations/{saved['continuationId']}")
        else:
            stale = client.post(root + f'/assistant/decisions/{request_id}/answers', json={
                'answers': [{'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['8s']}]
            })
        hub.unsubscribe(sub)
        assert stale.status_code == 409 and stale.json()['code'] == 'decision_version_invalidated'
        assert hub.drain(sub)[2] == {'active': [], 'changedConversationIds': [conv['conversationId']]}
        expired = read_decision(client, root, request_id)
        assert expired['status'] == 'invalidated'
        assert not runs
        if not next_mode:
            return
        assert expired['answers'][0]['customText'] == answer

        ask_turn(client, root, '创建另一个独立任务', mode=next_mode)
        assert len(runs) == 1
        assert all(answer not in row['content'] for row in runs[0].messages)


def test_fault_injections_restart_after_answer_and_restart_after_business_write(fake_default_agent, monkeypatch):
    local = fake_default_agent

    continuation_runs = []
    execution_runs = []
    crash_after_write = {'enabled': True}
    record_receipt = DecisionStore.record_accepted_receipt

    def record_or_crash(self, project_id, turn_id, call_id, command, fingerprint, receipt):
        if crash_after_write['enabled'] and command.get('payload', {}).get('name') == 'final-plan.md':
            raise RuntimeError('Simulated interruption after the business commit and before the task receipt')
        return record_receipt(self, project_id, turn_id, call_id, command, fingerprint, receipt)

    monkeypatch.setattr(DecisionStore, 'record_accepted_receipt', record_or_crash)

    async def stream(self, run: RunContext):
        gateway = ToolGateway(self.business, run)
        try:
            if run.task_stage == 'planning':
                yield await ask_event(gateway, 'cli:ask-1', plan='Initial plan before the duration is confirmed.')
                yield {'type': 'delta', 'text': '请选择时长。'}
            elif run.task_stage == 'resuming':
                continuation_runs.append(str(run.turn_id))
                assert '12 秒，最后留 3 秒空镜' in run.messages[-1]['content']
                assert run.messages[-1]['role'] == 'user'
                assert sum('12 秒，最后留 3 秒空镜' in row['content'] for row in run.messages) == 1
                assert any(row['content'] == 'Unrelated answer' for row in run.messages[:-1])
                await gateway.call('plan', 'update_plan', {
                    'summary': '新版计划：总长 12 秒，最后留 3 秒空镜。',
                    'steps': ['制作分镜', '制作旁白'],
                })
                yield {'type': 'delta', 'text': '新版计划：总长 12 秒，最后留 3 秒空镜。'}
            elif run.task_stage == 'executing':
                execution_runs.append(str(run.turn_id))
                assert all('ask_user_answer_continuation' not in row['content'] for row in run.messages)
                task = self.business.decisions.task_for_turn(run.project_id, run.turn_id)
                for step, name in zip(task['plan']['steps'], ['final-plan.md', 'narration.md']):
                    if step['status'] == 'completed':
                        continue
                    outcome = await gateway.call(
                        f'cli:{step_operation_id(task, step)}', 'execute_command',
                        {'type': 'asset.writeText', 'payload': {'name': name, 'text': '12 秒成片，结尾 3 秒空镜'}},
                    )
                    assert outcome.error is None
                yield {'type': 'delta', 'text': '执行完成。'}
            else:
                yield {'type': 'delta', 'text': 'Unrelated answer'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    headers = session_headers()
    turn_id = str(uuid4())

    with TestClient(create_app(local), headers=headers) as client1:
        pid, root = open_project(client1, 'Fault Recovery')
        first = ask_turn(client1, root, '制定宣传片计划', turn_id=turn_id)
        original_conversation = first['conversationId']
        interleaved = frames(client1.post(root + '/assistant/turns', json={
            'id': str(uuid4()), 'conversationId': original_conversation, 'text': 'Unrelated task',
        }))
        assert interleaved[-1]['error'] is None
        ans = submit_answer(client1, root, first['decisions'][0], 'duration', 'custom',
                            selectedOptionIds=[], customText='12 秒，最后留 3 秒空镜')
        continuation_id = ans['continuationId']
        assert ans['status'] == 'answer_saved'
        assert continuation_runs == []
        assert client1.post(root + f'/assistant/tasks/{turn_id}/confirm-plan', json={'planRevision': 1}).status_code == 409
        other = str(uuid4())
        assert client1.post(root + '/assistant/conversations', json={'id': other}).status_code == 200
        stale = client1.post(root + f'/assistant/continuations/{continuation_id}')
        assert stale.status_code == 409 and stale.json()['code'] == 'task_conversation_changed'
        current = client1.get(root + '/assistant').json()
        assert current['conversationId'] == other and current['messages'] == []
        assert client1.post(root + f'/assistant/conversations/{original_conversation}/activate').status_code == 200

    with TestClient(create_app(local), headers=headers) as client2:
        loaded = client2.get(root + '/assistant').json()
        assert continuation_runs == []
        assert loaded['decisions'][0]['status'] == 'answer_saved'
        assert loaded['tasks'][0]['stage'] == 'answer_saved'
        assert [m['role'] for m in loaded['messages']] == ['user', 'assistant', 'user', 'assistant']

        assert client2.post(root + '/open').status_code == 200
        continuation_url = root + f'/assistant/continuations/{continuation_id}'
        with monkeypatch.context() as unavailable:
            unavailable.setattr(agent, 'runtime_available', lambda _: False)
            hub = client2.app.state.event_hub
            sub = client2.portal.call(hub.subscribe, pid)
            rejected = client2.post(continuation_url, headers={'Accept-Language': 'en-US'})
            hub.unsubscribe(sub)
            assert rejected.status_code == 503
            assert hub.drain(sub)[2] == {'active': [], 'changedConversationIds': [original_conversation]}
        en = client2.get(root + '/assistant', headers={'Accept-Language': 'en-US'}).json()
        zh = client2.get(root + '/assistant', headers={'Accept-Language': 'zh-CN'}).json()
        assert en['revision'] == zh['revision']
        for key in ('tasks', 'decisions'):
            assert en[key][0]['errorCode'] == zh[key][0]['errorCode'] == 'continuation_resume_failed'
            assert 'saved answer' in en[key][0]['error']
            assert '已保存的答案' in zh[key][0]['error']
        assert en['decisions'][0]['status'] == 'resume_failed'
        assert continuation_runs == []
        cont_resp = client2.post(continuation_url)
        assert cont_resp.status_code == 200
        cont_events = frames(cont_resp)
        assert cont_events[-1]['error'] is None
        assert len(continuation_runs) == 1

        cont_again = frames(client2.post(root + f'/assistant/continuations/{continuation_id}'))
        assert cont_again[-1]['error'] is None
        assert len(continuation_runs) == 1

        conv_after_plan = cont_again[-1]['conversation']
        task_state = conv_after_plan['tasks'][0]
        assert task_state['stage'] == 'waiting_confirmation'
        assert task_state['error'] is None and task_state['errorCode'] is None
        assert conv_after_plan['messages'][:len(en['messages'])] == en['messages']
        assert task_state['planRevision'] == 2
        assert '12 秒' in task_state['plan']['summary'] and '3 秒空镜' in task_state['plan']['summary']
        assert len(client2.get(root).json()['assets']) == 0
        assert [m['role'] for m in conv_after_plan['messages']] == ['user', 'assistant', 'user', 'assistant', 'assistant']

        stale_confirm = client2.post(root + f'/assistant/tasks/{turn_id}/confirm-plan', json={'planRevision': 99})
        assert stale_confirm.status_code == 409
        with monkeypatch.context() as unavailable:
            unavailable.setattr(agent, 'runtime_available', lambda _: False)
            unavailable_confirm = client2.post(root + f'/assistant/tasks/{turn_id}/confirm-plan', json={'planRevision': 2})
            assert unavailable_confirm.status_code == 503
        still_ready = client2.get(root + '/assistant').json()['tasks'][0]
        assert still_ready['stage'] == 'waiting_confirmation' and still_ready['confirmedPlanRevision'] is None
        assert still_ready['error'] is None and still_ready['errorCode'] is None

        exec_resp = client2.post(root + f'/assistant/tasks/{turn_id}/confirm-plan', json={'planRevision': 2})
        assert exec_resp.status_code == 200
        assert len(execution_runs) == 1
        assert len(client2.get(root).json()['assets']) == 1

    crash_after_write['enabled'] = False
    with TestClient(create_app(local), headers=headers) as client3:
        assert client3.post(root + '/open').status_code == 200
        recovered = client3.get(root + '/assistant').json()['tasks'][0]
        assert recovered['stage'] == 'status_unknown'
        assert [step['status'] for step in recovered['plan']['steps']] == ['completed', 'pending']
        assert client3.post(root + f'/assistant/tasks/{turn_id}/confirm-plan', json={'planRevision': 2}).status_code == 409
        assert len(execution_runs) == 1
        assets = client3.get(root).json()['assets']
        assert len(assets) == 1
        assert assets[0]['name'] == 'final-plan.md'
        adjustment = client3.post(root + f'/assistant/tasks/{turn_id}/adjust-plan', json={'planRevision': 2}).json()
        assert set(adjustment) == {'task'}
        adjusted = adjustment['task']
        assert adjusted['planRevision'] == 3
        assert adjusted['error'] is None and adjusted['errorCode'] is None
        finished = frames(client3.post(root + f'/assistant/tasks/{turn_id}/confirm-plan', json={'planRevision': 3}))
        assert finished[-1]['conversation']['tasks'][0]['stage'] == 'completed'
        delivered = client3.get(root).json()['assets']
        assert sorted(asset['name'] for asset in delivered) == ['final-plan.md', 'narration.md']
        assert next(asset for asset in delivered if asset['name'] == 'final-plan.md') == assets[0]


def test_followup_ask_turn_continues_existing_plan_into_revision_v2(fake_default_agent, monkeypatch):
    from opendirector.agent.tools import build_ask_mode_guidance

    observed_plans = []
    continuation_messages = []

    async def followup_stream(self, run: RunContext):
        gateway = ToolGateway(self.business, run)
        try:
            if run.task_stage == 'planning':
                observed_plans.append((str(run.task_id), run.current_plan))
                if run.current_plan:
                    assert any(duration in row['content'] for row in run.messages if row['role'] == 'user')
                    assert all('ask_user_answer_continuation' not in row['content'] for row in run.messages)
                if run.current_plan is None:
                    yield await ask_event(gateway, 'cli:ask-world')
                    yield {'type': 'delta', 'text': '请先选择核心方向。'}
                elif '改为三位主角' in run.messages[-1]['content']:
                    yield {'type': 'delta', 'text': '明白，我会修改人物安排。'}
                elif '沿用原版方案' in run.messages[-1]['content']:
                    await gateway.call('save-existing-plan', 'update_plan', {
                        'summary': run.current_plan['summary'],
                        'steps': [step['content'] for step in run.current_plan['steps']],
                    })
                    yield {'type': 'delta', 'text': '已保存方案，可重新确认。'}
                else:
                    guidance = build_ask_mode_guidance(run.current_plan)
                    assert 'Active unconfirmed plan in this conversation' in guidance
                    assert '遗潮纪 v1' in guidance
                    yield await ask_event(gateway, 'cli:ask-cast', [{
                        'id': 'cast_arc',
                        'question': '男女主角的关系张力采用哪种方向？',
                        'options': [
                            {'id': 'rivals', 'label': '各怀秘密的搭档', 'impact': '领潮人与公会抄录员围绕同一本名册试探与合作。'},
                            {'id': 'mentor', 'label': '师徒传承', 'impact': '围绕航道歌失传展开。'},
                        ],
                    }])
                    yield {'type': 'delta', 'text': '请选择男女主角的关系张力方向。'}
            elif run.task_stage == 'resuming':
                continuation_messages.append(run.messages[-1]['content'])
                assert 'ask_user_answer_continuation' in run.messages[-1]['content']
                assert all('ask_user_answer_continuation' not in row['content'] for row in run.messages[:-1])
                rev = (run.current_plan or {}).get('revision') or 0
                summary = '遗潮纪 v1：潮水归还失城' if rev == 0 else '遗潮纪 v2：潮水归还失城 + 各怀秘密的双主角'
                await gateway.call(f'plan-{rev + 1}', 'update_plan', {
                    'summary': summary,
                    'steps': ['确立规则', '双主角冲突'] if rev >= 1 else ['确立规则'],
                })
                yield {'type': 'delta', 'text': summary}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', followup_stream)
    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Follow-up Ask')
        t1 = str(uuid4())
        conv = ask_turn(client, root, '给出一个异世界世界观', turn_id=t1)
        ans1 = submit_answer(client, root, conv['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
        duration = ans1['decision']['answers'][0]['displayText']
        frames(client.post(root + f"/assistant/continuations/{ans1['continuationId']}"))
        conv1 = client.get(root + '/assistant').json()
        assert len(conv1['tasks']) == 1
        assert conv1['tasks'][0]['taskId'] == t1
        assert conv1['tasks'][0]['planRevision'] == 1
        assert conv1['tasks'][0]['stage'] == 'waiting_confirmation'

        t2 = str(uuid4())
        conv2 = ask_turn(client, root, '丰富一下男女主角人设', turn_id=t2)
        assert observed_plans[-1][0] == t1
        assert observed_plans[-1][1]['revision'] == 1
        assert len(conv2['tasks']) == 1
        assert conv2['tasks'][0]['stage'] == 'waiting_input'
        dec2 = next(d for d in conv2['decisions'] if d['turnId'] == t2)
        assert dec2['taskId'] == t1
        assert dec2['status'] == 'waiting_input'

        ans2 = submit_answer(client, root, dec2, 'cast_arc', 'options', selectedOptionIds=['rivals'])
        frames(client.post(root + f"/assistant/continuations/{ans2['continuationId']}"))
        assert '各怀秘密的搭档' in continuation_messages[-1]
        assert 'Latest user refinement request for this decision:\n丰富一下男女主角人设' in continuation_messages[-1]
        conv3 = client.get(root + '/assistant').json()
        assert len(conv3['tasks']) == 1
        assert conv3['tasks'][0]['planRevision'] == 2
        assert '双主角' in conv3['tasks'][0]['plan']['summary']

        ask_turn(client, root, '把新版计划改为三位主角')
        conv4 = client.get(root + '/assistant').json()
        assert conv4['tasks'][0]['plan'] == conv3['tasks'][0]['plan']
        assert conv4['tasks'][0]['stage'] == 'planning'
        confirm_url = root + f'/assistant/tasks/{t1}/confirm-plan'
        blocked = client.post(confirm_url, json={'planRevision': 2})
        assert blocked.status_code == 409 and blocked.json()['code'] == 'plan_confirmation_required'

        t4 = str(uuid4())
        tasks = ask_turn(client, root, '沿用原版方案，请重新保存', turn_id=t4)['tasks']
        assert len(tasks) == 1 and tasks[0]['taskId'] == t1
        assert tasks[0]['stage'] == 'waiting_confirmation'
        assert tasks[0]['planRevision'] == 3
        assert tasks[0]['plan']['updatedAtTurnId'] == t4
        assert tasks[0]['plan']['steps'] == conv3['tasks'][0]['plan']['steps']
        stale = client.post(confirm_url, json={'planRevision': 2})
        assert stale.status_code == 409 and stale.json()['code'] == 'plan_revision_stale'


def test_duplicate_turn_request_does_not_interrupt_confirmable_plan(fake_default_agent, monkeypatch):
    async def stream(runtimes, run):
        gateway = ToolGateway(runtimes.business, run)
        try:
            if run.task_stage == 'planning':
                yield await ask_event(gateway, 'cli:ask-1')
            elif run.task_stage == 'resuming':
                saved = await gateway.call('cli:plan-1', 'update_plan', {
                    'summary': '8 秒紧凑方案', 'steps': ['写出分镜稿'],
                })
                assert saved.error is None
                yield {'type': 'task', 'task': saved.value['task']}
                yield {'type': 'delta', 'text': '已保存计划 v1。'}
            elif run.task_stage == 'executing':
                step_op = step_operation_id(
                    {'taskId': str(run.task_id), 'planRevision': 1},
                    run.current_plan['steps'][0],
                )
                wrote = await gateway.call(f'cli:{step_op}', 'execute_command', {
                    'type': 'asset.writeText', 'payload': {'name': 'shot.md', 'text': '8 秒分镜'},
                })
                assert wrote.error is None
                yield {'type': 'delta', 'text': '执行完毕。'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Duplicate Turn Guard')
        tid = str(uuid4())
        conv = ask_turn(client, root, '规划一段短片', turn_id=tid)
        ans = submit_answer(client, root, conv['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
        frames(client.post(root + f"/assistant/continuations/{ans['continuationId']}"))
        before = client.get(root + '/assistant').json()['tasks'][0]
        assert before['stage'] == 'waiting_confirmation' and before['planRevision'] == 1

        dup_events = frames(client.post(root + '/assistant/turns', json={
            'id': tid, 'runtime': 'default', 'mode': 'ask', 'text': '规划一段短片',
        }))
        assert dup_events[-1]['error'] is not None
        after_dup = client.get(root + '/assistant').json()['tasks'][0]
        assert after_dup['stage'] == 'waiting_confirmation' and after_dup['planRevision'] == 1

        exec_events = frames(client.post(root + f'/assistant/tasks/{tid}/confirm-plan', json={'planRevision': 1}))
        assert exec_events[-1]['error'] is None
        assert exec_events[-1]['conversation']['tasks'][0]['stage'] == 'completed'


def test_invalidated_answer_clears_resume_failure(fake_default_agent, monkeypatch):
    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Invalidated retry')
        asset_id = write_script(client, pid, root)
        asked = ask_turn(client, root, 'Plan', runtime='codex', assets=[asset_id])
        saved = submit_answer(client, root, asked['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
        url = root + f"/assistant/continuations/{saved['continuationId']}"
        with monkeypatch.context() as unavailable:
            unavailable.setattr(agent, 'runtime_available', lambda _: False)
            assert client.post(url).status_code == 503
        failed = client.get(root + '/assistant').json()
        for key in ('tasks', 'decisions'):
            assert failed[key][0]['errorCode'] == 'continuation_resume_failed'

        delete_script(client, pid, root, asset_id)
        current = client.get(root + '/assistant').json()
        retry = client.post(url)
        assert retry.status_code == 409 and retry.json()['code'] == 'decision_version_invalidated'
        for state in (current, client.get(root + '/assistant').json()):
            assert state['tasks'][0]['stage'] == 'interrupted'
            assert state['decisions'][0]['status'] == 'invalidated'
            for key in ('tasks', 'decisions'):
                assert state[key][0]['errorCode'] is None and state[key][0]['error'] is None


def begin_answer_continuation(fake_default_agent, mode, *, interrupt_first=False, dispatched=True):
    headers = session_headers()
    with TestClient(create_app(fake_default_agent), headers=headers) as client:
        pid, root = open_project(client, 'Saved before restart')
        task_id = uuid4()
        project_id = UUID(pid)
        projects = CreationProjects(fake_default_agent)
        store = DecisionStore(projects)
        if interrupt_first:
            started = agent.Conversations(projects).update(
                project_id, headers['X-OpenDirector-Session'],
                begin={'id': str(task_id), 'role': 'user', 'text': 'Plan', 'mode': mode,
                       'runtime': 'default', 'model': 'test-model'},
            )
            store.begin_task(project_id, UUID(started['conversationId']), task_id,
                             mode=mode, runtime='default', referenced_asset_ids=[])
            store.record_question(project_id, task_id, 'first', AskUserInput(questions=SAMPLE_QUESTIONS))
            asked = client.get(root + '/assistant').json()
            assert asked['messages'][-1]['status'] == 'interrupted'
        else:
            asked = ask_turn(client, root, 'Plan', turn_id=task_id, mode=mode)
        saved = submit_answer(client, root, asked['decisions'][0], 'duration', 'custom', customText='12 seconds')
    cid = UUID(saved['continuationId'])
    store.claim_continuation(project_id, headers['X-OpenDirector-Session'], cid)
    if dispatched:
        store.mark_model_dispatched(project_id, task_id, cid)
    agent.Conversations(projects).update(
        project_id, headers['X-OpenDirector-Session'], conversation_id=UUID(asked['conversationId']),
        begin_segment={'turnId': str(cid), 'taskId': str(task_id), 'segmentKind': 'continuation'},
    )
    return headers, root, project_id, task_id, asked, cid, store


@pytest.mark.parametrize('saved_plan', [False, True])
def test_replay_answer_after_restart(fake_default_agent, saved_plan):
    headers, root, pid, _, asked, cid, store = begin_answer_continuation(
        fake_default_agent, 'ask', dispatched=saved_plan,
    )
    if saved_plan:
        store.save_plan(pid, cid, UpdatePlanInput(summary='Draft'))
    with TestClient(create_app(LocalProjects(fake_default_agent.repository)), headers=headers) as client:
        assert client.post(root + '/open').status_code == 200
        current = client.get(root + '/assistant').json()
        replay = submit_answer(client, root, asked['decisions'][0], 'duration', 'custom', customText='12 seconds')
        assert replay['replayed'] and replay['continuationId'] == str(cid)
        assert replay['status'] == current['decisions'][0]['status'] == ('completed' if saved_plan else 'answer_saved')
        assert replay['task']['stage'] == current['tasks'][0]['stage']


@pytest.mark.parametrize('answered, interrupt_first', [(False, False), (True, False), (False, True)])
def test_restart_after_saving_followup_question(fake_default_agent, monkeypatch, answered, interrupt_first):
    headers, root, pid, _, asked, cid, store = begin_answer_continuation(
        fake_default_agent, 'ask', interrupt_first=interrupt_first,
    )
    question = store.record_question(pid, cid, 'followup', AskUserInput(questions=SAMPLE_QUESTIONS))['decision']
    if answered:
        saved = store.submit_answer(pid, headers['X-OpenDirector-Session'], question['requestId'], DecisionAnswerSubmit(
            answers=[{'questionId': 'duration', 'source': 'custom', 'customText': 'Fade out'}],
        ))

    prompts = []

    async def resume(runtimes, run):
        prompts.append(json.dumps(run.messages))
        gateway = ToolGateway(runtimes.business, run)
        try:
            result = await gateway.call('plan', 'update_plan', {'summary': '12 seconds with fade out'})
            assert result.error is None, result.error
            yield {'type': 'task', 'task': result.value['task']}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', resume)
    with TestClient(create_app(LocalProjects(fake_default_agent.repository)), headers=headers) as client:
        assert client.post(root + '/open').status_code == 200
        current = client.get(root + '/assistant').json()
        statuses = {d['requestId']: d['status'] for d in current['decisions']}
        assert statuses[asked['decisions'][0]['requestId']] == 'completed'
        assert statuses[question['requestId']] == ('answer_saved' if answered else 'waiting_input')
        assert current['tasks'][0]['stage'] == statuses[question['requestId']]
        assert frames(client.post(root + f'/assistant/continuations/{cid}'))[-1]['error'] is None
        assert not prompts
        if not answered:
            saved = submit_answer(client, root, question, 'duration', 'custom', customText='Fade out')
        url = root + f"/assistant/continuations/{saved['continuationId']}"
        for _ in range(2):
            assert frames(client.post(url))[-1]['conversation']['tasks'][0]['stage'] == 'waiting_confirmation'
        assert len(prompts) == 1 and '12 seconds' in prompts[0] and 'Fade out' in prompts[0]


@pytest.mark.parametrize('mode', ['ask', 'auto'])
def test_restart_after_saving_continuation_plan_returns_original_result(fake_default_agent, monkeypatch, mode):
    headers, root, project_id, task_id, asked, cid, store = begin_answer_continuation(fake_default_agent, mode)
    original = store.save_plan(project_id, cid, UpdatePlanInput(summary='12 seconds'))
    assert store.public_state(project_id, asked['conversationId'], cid)['decisions'][0]['status'] == 'resuming'

    executions = []

    async def execute(runtimes, run):
        executions.append(run.task_stage)
        gateway = ToolGateway(runtimes.business, run)
        try:
            step = run.current_plan['steps'][0]
            written = await gateway.call(f"cli:{step['operationId']}", 'execute_command', {
                'type': 'asset.writeText', 'payload': {'name': 'note.md', 'text': '12 seconds'},
            })
            assert written.error is None, written.error
            yield {'type': 'delta', 'text': 'Done'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', execute)
    with TestClient(create_app(LocalProjects(fake_default_agent.repository)), headers=headers) as client:
        assert client.post(root + '/open').status_code == 200
        current = client.get(root + '/assistant').json()
        assert current['tasks'][0]['plan'] == original['plan']
        assert current['decisions'][0]['status'] == 'completed'
        assert current['tasks'][0]['stage'] == 'waiting_confirmation'
        assert current['messages'][-1]['status'] == 'interrupted'
        replay = frames(client.post(root + f'/assistant/continuations/{cid}'))
        assert replay == [{
            'type': 'end',
            'seq': 0,
            'turnId': str(cid),
            'nextTurnId': None,
            'conversation': current,
            'error': None,
        }]
        assert executions == []
        for _ in range(2):
            response = client.post(root + f'/assistant/tasks/{task_id}/confirm-plan', json={
                'planRevision': original['plan']['revision'],
            })
            assert response.status_code == 200, response.text
            assert frames(response)[-1]['conversation']['tasks'][0]['stage'] == 'completed'
        assert executions == ['executing']
        assert len(client.get(root).json()['assets']) == 1


def test_answer_is_not_busy_while_another_conversation_runs(configured_agent, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    async def stream(runtimes, run):
        if run.mode == 'auto':
            entered.set()
            await asyncio.to_thread(release.wait, 10)
            yield {'type': 'delta', 'text': 'Done'}
        else:
            async for event in ask_stream(runtimes, run):
                yield event

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Independent conversations')
        asked = ask_turn(client, root, 'Plan')
        other = client.post(root + '/assistant/conversations', json={'id': str(uuid4())}).json()
        with ThreadPoolExecutor() as pool:
            running = pool.submit(client.post, root + '/assistant/turns', json={
                'id': str(uuid4()), 'conversationId': other['conversationId'], 'text': 'Background work',
            })
            try:
                assert entered.wait(5)
                path = root + f"/assistant/conversations/{asked['conversationId']}/activate"
                assert client.post(path).status_code == 200
                answer = submit_answer(client, root, asked['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
                assert answer['busy'] is False
            finally:
                release.set()
            assert frames(running.result(timeout=10))[-1]['error'] is None


@pytest.mark.parametrize('mode, plan_only, question', [
    ('ask', False, True), ('ask', False, False), ('auto', True, False),
])
def test_queued_planning_stays_in_its_conversation_after_switch(configured_agent, monkeypatch, mode, plan_only, question):
    entered, release = threading.Event(), threading.Event()
    first, second, other = uuid4(), uuid4(), uuid4()

    async def stream(runtimes, run):
        if run.turn_id == first:
            entered.set()
            await asyncio.to_thread(release.wait, 10)
            yield {'type': 'delta', 'text': 'Done'}
        elif question:
            async for event in ask_stream(runtimes, run):
                yield event
        else:
            saved = runtimes.business.decisions.save_plan(
                run.project_id, run.turn_id, UpdatePlanInput(summary='Write notes'),
            )
            yield {'type': 'task', 'task': saved['task']}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Background planning')
        path = root + '/assistant'
        cid = client.get(path).json()['conversationId']
        with ThreadPoolExecutor() as pool:
            running = pool.submit(client.post, path + '/turns', json={
                'id': str(first), 'conversationId': cid, 'text': 'Background work',
            })
            try:
                assert entered.wait(5)
                queued = client.post(path + '/messages', json={
                    'id': str(second), 'conversationId': cid, 'text': 'Plan', 'mode': mode, 'planOnly': plan_only,
                })
                assert queued.status_code == 202
                assert client.post(path + '/conversations', json={'id': str(other)}).status_code == 200
            finally:
                release.set()
            ends = [event for event in frames(running.result(timeout=10)) if event['type'] == 'end']
        assert ends[0]['nextTurnId'] == str(second)
        assert ends[-1]['turnId'] == str(second) and ends[-1]['error'] is None
        original = client.get(path + f'/conversations/{cid}').json()
        assert original['messages'][-1]['status'] == 'complete'
        task, = original['tasks']
        assert task['taskId'] == str(second) and task['conversationId'] == cid
        assert task['planOnly'] == plan_only
        if question:
            assert task['stage'] == 'waiting_input'
            request = original['decisions'][0]['requestId']
            rejected = client.post(path + f'/decisions/{request}/answers', json={
                'answers': [{'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['8s']}],
            })
        else:
            assert task['stage'] == 'waiting_confirmation'
            rejected = client.post(path + f'/tasks/{second}/confirm-plan', json={'planRevision': 1})
        assert rejected.status_code == 409 and rejected.json()['code'] == 'task_conversation_changed'
        current = client.get(path).json()
        assert current['conversationId'] == str(other) and not current.get('tasks') and current['messages'] == []


def test_finished_turn_releases_agent_session_and_queued_handoff_preserves_decisions(fake_default_agent, monkeypatch):
    gate = {'started': threading.Event(), 'release': threading.Event()}

    async def gated_ask_stream(runtimes, run):
        gateway = ToolGateway(runtimes.business, run)
        try:
            if run.messages[-1]['content'].startswith('先问'):
                yield await ask_event(gateway, 'cli:ask-1')
                gate['started'].set()
                await asyncio.to_thread(gate['release'].wait, 10)
                yield {'type': 'delta', 'text': '请先选择时长。'}
            else:
                yield {'type': 'delta', 'text': '已按新要求调整。'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', gated_ask_stream)
    headers = session_headers()
    session_id = headers['X-OpenDirector-Session']
    with TestClient(create_app(fake_default_agent), headers=headers) as client:
        pid, root = open_project(client, 'Queue and lease')
        cid = client.get(root + '/assistant').json()['conversationId']
        first, second = str(uuid4()), str(uuid4())
        with ThreadPoolExecutor() as pool:
            running = pool.submit(client.post, root + '/assistant/turns', json={
                'id': first, 'runtime': 'default', 'mode': 'ask', 'conversationId': cid, 'text': '先问时长',
            })
            assert gate['started'].wait(5)
            queued = client.post(root + '/assistant/messages', json={
                'id': second, 'runtime': 'default', 'mode': 'auto', 'conversationId': cid, 'text': '直接开始',
            })
            assert queued.status_code == 202
            gate['release'].set()
            events = frames(running.result(timeout=10))

        ends = [event for event in events if event['type'] == 'end']
        assert len(ends) == 2 and ends[0]['nextTurnId'] == second
        assert 'decisions' in ends[0]['conversation'] and ends[0]['conversation']['decisions']

        assert client.delete(f'/api/creation/sessions/{session_id}').status_code == 200
        renamed = client.post(root + '/commands', json={
            'type': 'project.rename', 'projectId': pid, 'commandId': str(uuid4()),
            'expectedVersions': [{'objectType': 'project', 'id': pid, 'revision': 1}],
            'payload': {'name': 'Queue and lease renamed'},
        })
        assert renamed.status_code == 200 and renamed.json()['status'] == 'applied'


@pytest.mark.parametrize('segment', ['turn', 'execution'])
def test_continuation_rejects_matching_active_non_continuation_id(configured_agent, monkeypatch, segment):
    entered, release = threading.Event(), threading.Event()

    async def stream(runtimes, run):
        if run.task_stage == 'planning':
            saved = runtimes.business.decisions.save_plan(
                run.project_id, run.turn_id, UpdatePlanInput(summary='Storyboard', steps=['Write notes']),
            )
            yield {'type': 'task', 'task': saved['task']}
            return
        entered.set()
        await asyncio.to_thread(release.wait, 5)
        yield {'type': 'delta', 'text': 'Done'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Continuation identity')
        if segment == 'execution':
            task_id = ask_turn(client, root, 'Plan')['tasks'][0]['taskId']
            url, body = root + f'/assistant/tasks/{task_id}/confirm-plan', {'planRevision': 1}
        else:
            url, body = root + '/assistant/turns', {'id': str(uuid4()), 'text': 'Chat'}
        with ThreadPoolExecutor() as pool:
            running = pool.submit(client.post, url, json=body)
            try:
                assert entered.wait(5)
                turn_id = client.get(root + '/assistant').json()['activeTurnId']
                refused = client.post(root + f'/assistant/continuations/{turn_id}')
            finally:
                release.set()
            assert refused.status_code == 409 and refused.json()['code'] == 'project_assistant_busy'
            assert frames(running.result(timeout=10))[-1]['error'] is None


def test_confirm_plan_rolls_back_claim_if_conversation_switched_before_launch(configured_agent, monkeypatch):
    async def plan_stream(runtimes, run):
        saved = runtimes.business.decisions.save_plan(
            run.project_id, run.turn_id, UpdatePlanInput(summary='8 seconds', steps=['Write notes']),
        )
        yield {'type': 'task', 'task': saved['task']}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', plan_stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Rollback confirm')
        task_id = uuid4()
        task, = ask_turn(client, root, '规划一段短片', turn_id=task_id)['tasks']
        assert task['stage'] == 'waiting_confirmation'
        other_conversation = uuid4()
        original_claim = DecisionStore.claim_plan_execution

        def switch_after_real_claim(self, project_id, session, *args, inspect_only=False, **kwargs):
            result = original_claim(self, project_id, session, *args, inspect_only=inspect_only, **kwargs)
            if not inspect_only:
                assert result['state'] == 'claimed'
                agent.Conversations(self.projects).activate(project_id, other_conversation, session, create=True)
            return result

        monkeypatch.setattr(DecisionStore, 'claim_plan_execution', switch_after_real_claim)
        failed = client.post(root + f'/assistant/tasks/{task_id}/confirm-plan', json={'planRevision': task['planRevision']})
        assert failed.status_code == 409
        assert client.get(root + '/assistant/conversations').json()['activeId'] == str(other_conversation)
        reverted = DecisionStore(CreationProjects(configured_agent)).get_task(UUID(pid), task_id)
        assert reverted['stage'] == 'waiting_confirmation'
        assert reverted['confirmedPlanRevision'] is None
        assert reverted['errorCode'] == 'plan_execution_start_failed' and reverted['error'] is None


@pytest.mark.parametrize('segment', ['continuation', 'execution'])
@pytest.mark.parametrize('checkpoint', ['preparation', 'dispatch', 'renamed', 'unrelated'])
def test_segment_rechecks_inputs_before_dispatch(configured_agent, monkeypatch, segment, checkpoint):
    dispatched = []
    continuation = segment == 'continuation'
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', ask_stream if continuation else note_stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Check inputs at dispatch')
        source = write_script(client, pid, root)
        removed = write_script(client, pid, root, 'other') if checkpoint == 'unrelated' else source
        initial = ask_turn(client, root, 'Plan', assets=[source])
        task_id = initial['tasks'][0]['taskId']
        if continuation:
            answer = submit_answer(client, root, initial['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
            path, body = root + f"/assistant/continuations/{answer['continuationId']}", None
            code = 'decision_version_invalidated'
        else:
            path, body = root + f'/assistant/tasks/{task_id}/confirm-plan', {'planRevision': 1}
            code = 'plan_revision_stale'

        async def prepare(*args):
            if checkpoint == 'preparation':
                await asyncio.to_thread(delete_script, client, pid, root, removed)
            return []

        async def stream(runtimes, run):
            if checkpoint == 'renamed':
                await asyncio.to_thread(rename_script, client, pid, root, source)
            elif checkpoint != 'preparation':
                await asyncio.to_thread(delete_script, client, pid, root, removed)
            await run.on_dispatched()
            dispatched.append(run.turn_id)
            async for event in note_stream(runtimes, run):
                yield event

        monkeypatch.setattr(agent, 'skills', prepare)
        monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
        result = client.post(path, json=body)
        task = DecisionStore(CreationProjects(configured_agent)).get_task(UUID(pid), task_id)
        assert not task.get('pendingModelTurnId')
        if checkpoint == 'unrelated':
            assert frames(result)[-1]['error'] is None and len(dispatched) == 1
            assert task['stage'] == ('waiting_confirmation' if continuation else 'completed')
            return
        if checkpoint == 'preparation':
            assert result.status_code == 409 and result.json()['code'] == code
        else:
            end = frames(result)[-1]
            assert end['error'] and end['conversation']['messages'][-1]['errorCode'] == code
        assert task['stage'] == ('interrupted' if continuation else 'waiting_confirmation')
        assert task['confirmedPlanRevision'] is None and not task['acceptedReceipts']
        assert [a['id'] for a in client.get(root).json()['assets']] == ([source] if checkpoint == 'renamed' else [])
        retry = client.post(path, json=body)
        assert retry.status_code == 409 and retry.json()['code'] == code
        assert not dispatched


@pytest.mark.parametrize('partitioned', [False, True])
@pytest.mark.parametrize('automatic_image_selection', [True, False])
def test_confirm_plan_merges_updated_draft_models_and_falls_back_when_original_agent_removed(
    tmp_path, monkeypatch, partitioned, automatic_image_selection
):
    local = LocalProjects(tmp_path)
    old_agent = dict(id=str(uuid4()), modelId='gpt-old', kind='agent', url='http://models.test/v1',
                     connectionType='api', protocol='openai', authMode='none', apiKey='')
    new_agent = dict(id=str(uuid4()), modelId='gpt-new', kind='agent', url='http://models.test/v1',
                     connectionType='api', protocol='openai', authMode='none', apiKey='')
    video_cfg = dict(id=str(uuid4()), modelId='seedance-test', kind='video', url='http://models.test/v1',
                     connectionType='api', protocol='volcengine', authMode='none', apiKey='')
    image_cfg = dict(id=str(uuid4()), modelId='image-test', kind='image')
    registry = {row['id']: row for row in (old_agent, new_agent, video_cfg, image_cfg)}

    def resolve_cfg(self, model_id, kind=None, *, include_harness=True):
        row = registry.get(str(model_id))
        if row is None or (kind and row['kind'] != kind):
            raise ProjectError('未找到所选模型配置。', 404)
        return dict(row)

    monkeypatch.setattr(ModelConfigs, 'resolve', resolve_cfg)
    monkeypatch.setattr(ModelConfigs, 'list', lambda self: [dict(row) for row in registry.values()])
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)

    seen_runs = []

    async def capture_stream(runtimes, run):
        seen_runs.append((
            run.config['id'] if run.config else None,
            dict(run.model_selections),
            run.automatic_image_selection,
        ))
        if run.task_stage == 'planning':
            saved = runtimes.business.decisions.save_plan(
                run.project_id, run.turn_id,
                UpdatePlanInput(summary='Inspect only', steps=[{'content': 'Verify setup', 'kind': 'inspection'}]),
            )
            yield {'type': 'task', 'task': saved['task']}
        else:
            gateway = ToolGateway(runtimes.business, run)
            try:
                step_id = run.current_plan['steps'][0]['id']
                op = run.current_plan['steps'][0]['operationId']
                checked = await gateway.call(f'cli:{op}', 'complete_step', {'stepId': step_id, 'summary': 'Checked'})
                assert checked.error is None
                yield {'type': 'delta', 'text': 'Done.'}
            finally:
                await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', capture_stream)
    with TestClient(create_app(local), headers=session_headers()) as client:
        if partitioned:
            client.headers['X-OpenDirector-Client-Partition'] = str(uuid4())
        _, root = open_project(client, 'Draft Model Merge')
        tid = str(uuid4())
        conv = frames(client.post(root + '/assistant/turns', json={
            'id': tid, 'runtime': 'default', 'mode': 'ask', 'text': '规划视频',
            'modelId': old_agent['id'], 'modelSelections': {'agent': old_agent['id']},
        }))[-1]['conversation']
        task = conv['tasks'][0]

        registry.pop(old_agent['id'])
        assert client.put(root + '/assistant/draft', json={
            'conversationId': conv['conversationId'],
            'draft': '',
            'runtime': 'default',
            'modelSelections': {'agent': new_agent['id'], 'video': video_cfg['id'], 'image': image_cfg['id']},
            'automaticImageSelection': automatic_image_selection,
        }).status_code == 200

        path = root + f'/assistant/tasks/{tid}/confirm-plan'
        body = {'planRevision': task['planRevision']}
        done = frames(client.post(path, json=body))
        assert done[-1]['error'] is None
        assert done[-1]['conversation']['tasks'][0]['stage'] == 'completed'
        expected = {'agent': new_agent['id'], 'video': video_cfg['id'], 'image': image_cfg['id']}
        assert seen_runs[-1] == (new_agent['id'], expected, automatic_image_selection)
        assert done[-1]['conversation']['modelSelections'] == expected
        assert done[-1]['conversation']['automaticImageSelection'] is automatic_image_selection
        replay = frames(client.post(path, json=body))
        assert replay[-1]['conversation']['modelSelections'] == expected
        assert replay[-1]['conversation']['automaticImageSelection'] is automatic_image_selection
        assert len(seen_runs) == 2


@pytest.mark.parametrize('segment', ['continuation', 'execution'])
@pytest.mark.parametrize('runtime', ['codex', 'default'])
@pytest.mark.parametrize('same_client', [True, False])
def test_task_segment_uses_requesting_clients_image_selection(configured_agent, monkeypatch, segment, runtime, same_client):
    seen = []

    async def stream(runtimes, run):
        gateway = ToolGateway(runtimes.business, run)
        try:
            if run.task_stage != 'planning':
                seen.append((run.model_selections.get('image'), run.automatic_image_selection))
            if run.task_stage == 'planning' and segment == 'continuation':
                yield await ask_event(gateway, 'cli:ask')
            elif run.task_stage == 'executing':
                step = run.current_plan['steps'][0]
                outcome = await gateway.call(f"cli:{step['operationId']}", 'complete_step', {
                    'stepId': step['id'], 'summary': 'Inspected',
                })
                assert outcome.error is None
            else:
                saved = await gateway.call('cli:plan', 'update_plan', {
                    'summary': 'Inspect', 'steps': [{'content': 'Inspect source', 'kind': 'inspection'}],
                })
                assert saved.error is None
                yield {'type': 'task', 'task': saved.value['task']}
            yield {'type': 'delta', 'text': 'Done'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Partitioned image selection')
        named = {'X-OpenDirector-Client-Partition': 'named-browser'}
        client.headers.update(named)
        planned = ask_turn(client, root, 'Inspect the source', runtime=runtime, automaticImageSelection=True)
        selected = str(uuid4())
        draft = {
            'conversationId': planned['conversationId'],
            'runtime': runtime,
            'modelSelections': {'image': selected},
            'automaticImageSelection': False,
        }
        assert client.put(root + '/assistant/draft', json=draft).status_code == 200
        assert client.get(root + '/assistant', headers={'X-OpenDirector-Client-Partition': ''}).json()['modelSelections'] == {}

        if not same_client:
            client.headers['X-OpenDirector-Client-Partition'] = 'other-browser'
        if segment == 'continuation':
            answered = submit_answer(client, root, planned['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
            response = client.post(root + f"/assistant/continuations/{answered['continuationId']}")
        else:
            task = planned['tasks'][0]
            response = client.post(root + f"/assistant/tasks/{task['taskId']}/confirm-plan",
                                   json={'planRevision': task['planRevision']})
        assert response.status_code == 200, response.text
        completed = frames(response)[-1]
        assert completed['error'] is None
        if same_client:
            assert seen == [(selected, False)]
            assert completed['conversation']['modelSelections']['image'] == selected
            assert completed['conversation']['automaticImageSelection'] is False
        else:
            assert seen == [(None, True)]
            assert completed['conversation']['modelSelections'].get('image') is None


@pytest.mark.parametrize('runtime', ['default', 'opencode', 'claude', 'codex', 'deepseek', 'pi'])
def test_supported_ask_runtimes_stream_decisions(fake_default_agent, runtime):
    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Ask runtime')
        response = client.post(root + '/assistant/turns', json={
            'id': str(uuid4()), 'runtime': runtime, 'mode': 'ask', 'text': 'Plan a video',
        })
        assert response.status_code == 200
        events = frames(response)
        decision_event = next(event for event in events if event['type'] == 'decision')
        assert decision_event['decision'] == events[-1]['conversation']['decisions'][0]
        assert decision_event['task']['runtime'] == runtime
        assert events[-1]['error'] is None


def test_answers_and_segments_reject_other_conversations_and_preview_windows(fake_default_agent):
    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Answer ownership')
        asked = ask_turn(client, root, 'Plan')
        decision = asked['decisions'][0]
        answer_url = root + f"/assistant/decisions/{decision['requestId']}/answers"
        payload = {'answers': [{'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['8s']}]}
        preview_headers = {**session_headers(), 'X-OpenDirector-Allow-Preview': 'true'}
        preview = client.post(root + '/open-canvas', headers=preview_headers)
        assert preview.status_code == 200 and preview.json()['editing']['mode'] == 'preview'
        assert client.post(answer_url, json=payload, headers=preview_headers).status_code == 409
        other = str(uuid4())
        assert client.post(root + '/assistant/conversations', json={'id': other}).status_code == 200
        rejected = client.post(answer_url, json=payload)
        assert rejected.status_code == 409 and rejected.json()['code'] == 'task_conversation_changed'
        assert client.post(root + f"/assistant/conversations/{asked['conversationId']}/activate").status_code == 200
        answer = client.post(answer_url, json=payload).json()
        assert client.post(root + f"/assistant/continuations/{answer['continuationId']}",
                           headers=preview_headers).status_code == 409
        assert read_decision(client, root, decision['requestId'])['status'] == 'answer_saved'


@pytest.mark.parametrize('segment', ['continuation', 'execution'])
def test_codex_default_model_allows_retry_after_launch_failure(configured_agent, monkeypatch, segment):
    attempts = []

    async def choices(runtime):
        assert runtime == 'codex'
        return [{'id': 'test-codex', 'isDefault': True}]

    async def stream(self, run, gateway):
        assert run.runtime_model == 'test-codex'
        if run.task_stage == 'planning' and segment == 'continuation':
            yield await ask_event(gateway, 'cli:ask')
            return
        if run.task_stage != 'planning':
            attempts.append(run.turn_id)
            if len(attempts) == 1:
                raise FileNotFoundError('Codex failed to start')
            await run.on_dispatched()
        if run.task_stage == 'executing':
            step = run.current_plan['steps'][0]
            result = await gateway.call(f"cli:{step['operationId']}", 'complete_step', {
                'stepId': step['id'], 'summary': 'Inspected',
            })
            assert result.error is None
            yield {'type': 'delta', 'text': 'Done'}
        else:
            saved = await gateway.call('cli:plan', 'update_plan', {
                'summary': 'Inspect', 'steps': [{'content': 'Inspect source', 'kind': 'inspection'}],
            })
            assert saved.error is None
            yield {'type': 'task', 'task': saved.value['task']}

    monkeypatch.setattr(catalog, 'model_choices', choices)
    monkeypatch.setattr(native.NativeRuntime, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Codex launch')
        asked = ask_turn(client, root, 'Plan', runtime='codex')
        if segment == 'continuation':
            answer = submit_answer(client, root, asked['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
            path = root + f"/assistant/continuations/{answer['continuationId']}"
            body = None
        else:
            task = asked['tasks'][0]
            path = root + f"/assistant/tasks/{task['taskId']}/confirm-plan"
            body = {'planRevision': task['planRevision']}

        failure = frames(client.post(path, json=body, headers={'Accept-Language': 'en-US'}))[-1]
        assert failure['error']
        failed = failure['conversation']['tasks'][0]
        code = 'continuation_resume_failed' if segment == 'continuation' else 'plan_execution_start_failed'
        assert failed['errorCode'] == code and 'Retry' in failed['error']
        zh = client.get(root + '/assistant', headers={'Accept-Language': 'zh-CN'}).json()['tasks'][0]
        assert zh['errorCode'] == code and '重试' in zh['error']
        assert len(attempts) == 1
        retry = client.post(path, json=body)
        assert retry.status_code == 200, retry.text
        end = frames(retry)[-1]
        assert end['error'] is None
        assert end['conversation']['tasks'][0]['stage'] == ('waiting_confirmation' if segment == 'continuation' else 'completed')
        for state in (end['conversation'], client.get(root + '/assistant').json()):
            for record in state['tasks'] + state['decisions']:
                assert record['error'] is None and record['errorCode'] is None
        assert len(attempts) == 2 and attempts[0] == attempts[1]


@pytest.mark.parametrize('segment', ['continuation', 'execution'])
def test_non_owner_cannot_recover_interrupted_segment(fake_default_agent, segment):
    headers = session_headers()
    with TestClient(create_app(fake_default_agent), headers=headers) as client:
        pid, root = open_project(client, 'Interrupted segment')
        asked = ask_turn(client, root, 'Plan')
        answer = submit_answer(client, root, asked['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
        store = DecisionStore(CreationProjects(fake_default_agent))
        continuation_id = UUID(answer['continuationId'])
        task_id = UUID(answer['task']['taskId'])
        store.claim_continuation(UUID(pid), headers['X-OpenDirector-Session'], continuation_id)
        store.mark_model_dispatched(UUID(pid), task_id, continuation_id)
        file = next(fake_default_agent.repository.glob('**/agent-runs/decisions.json'))
        original = file.read_bytes()

        if segment == 'continuation':
            rejected = client.post(root + f'/assistant/continuations/{continuation_id}', headers=session_headers())
        else:
            rejected = client.post(root + f'/assistant/tasks/{task_id}/confirm-plan',
                                   headers=session_headers(), json={'planRevision': 1})
        assert rejected.status_code == 409 and rejected.json()['code'] == 'session_expired', rejected.text
        assert file.read_bytes() == original
        assert read_decision(client, root, asked['decisions'][0]['requestId'])['status'] == 'status_unknown'


@pytest.mark.parametrize('scenario', ['stop', 'read_only', 'busy'])
def test_undispatched_continuation_retries_once(fake_default_agent, monkeypatch, scenario):
    headers = session_headers()
    entered = threading.Event()
    dispatched = []

    async def stream(self, run):
        if scenario == 'stop' and not entered.is_set():
            entered.set()
            await asyncio.wait_for(asyncio.Event().wait(), timeout=10)
        await run.on_dispatched()
        dispatched.append(run.turn_id)
        self.business.decisions.save_plan(run.project_id, run.turn_id, UpdatePlanInput(summary='Inspect', steps=['Inspect']))
        yield {'type': 'delta', 'text': 'Inspect'}

    with TestClient(create_app(fake_default_agent), headers=headers) as client:
        pid, root = open_project(client, 'Retry continuation')
        asked = ask_turn(client, root, 'Plan')
        answer = submit_answer(client, root, asked['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
        cid = UUID(answer['continuationId'])
        path = root + f'/assistant/continuations/{cid}'
        monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
        if scenario == 'stop':
            with ThreadPoolExecutor() as pool:
                request = pool.submit(client.post, path)
                assert entered.wait(5)
                assert client.post(root + f'/assistant/turns/{cid}/stop').status_code == 200
                stopped = frames(request.result(timeout=5))[-1]['conversation']
            task, decision = stopped['tasks'][0], stopped['decisions'][0]
            assert task['stage'] == decision['status'] == 'answer_saved'
            for record in (task, decision):
                assert record.get('error') is None and record.get('errorCode') is None
        else:
            store = DecisionStore(CreationProjects(fake_default_agent))
            store.claim_continuation(UUID(pid), headers['X-OpenDirector-Session'], cid)
            public_state = DecisionStore.public_state

            def read_only(self, *args, **kwargs):
                if scenario == 'read_only':
                    monkeypatch.setattr(DecisionStore, 'public_state', public_state)
                return public_state(self, *args, **kwargs, read_only=True)

            monkeypatch.setattr(DecisionStore, 'public_state', read_only)
            if scenario == 'busy':
                busy = client.post(path)
                assert busy.status_code == 409 and busy.json()['code'] == 'storage_busy'
                assert not dispatched
                monkeypatch.setattr(DecisionStore, 'public_state', public_state)

        for _ in range(2):
            response = client.post(path)
            assert response.status_code == 200
            assert frames(response)[-1]['conversation']['decisions'][0]['status'] == 'completed'
            assert dispatched == [cid]


@pytest.mark.parametrize('scenario', ['transient', 'busy', 'dispatched'])
def test_confirm_plan_after_read_only_recovery(fake_default_agent, monkeypatch, scenario):
    headers, root, pid, task_id, _, cid, store = begin_answer_continuation(fake_default_agent, 'ask')
    store.save_plan(pid, cid, UpdatePlanInput(summary='Inspect', steps=[{'content': 'Inspect', 'kind': 'inspection'}]))
    store.finalize_segment(pid, cid, reply_text='Inspect', segment_status='complete')
    claim = store.claim_plan_execution(pid, headers['X-OpenDirector-Session'], task_id, agent.PlanConfirmInput(planRevision=1))
    execution_id = UUID(claim['continuationId'])
    if scenario == 'dispatched':
        store.mark_model_dispatched(pid, task_id, execution_id)
    public_state = DecisionStore.public_state
    dispatched = []

    def read_only(self, *args, **kwargs):
        if scenario != 'busy':
            monkeypatch.setattr(DecisionStore, 'public_state', public_state)
        kwargs['read_only'] = True
        return public_state(self, *args, **kwargs)

    async def stream(self, run):
        dispatched.append(run.turn_id)
        await run.on_dispatched()
        gateway = ToolGateway(self.business, run)
        try:
            step = run.current_plan['steps'][0]
            result = await gateway.call(f"cli:{step['operationId']}", 'complete_step', {
                'stepId': step['id'], 'summary': 'Inspected',
            })
            assert result.error is None
            yield {'type': 'delta', 'text': 'Done'}
        finally:
            await gateway.close()

    monkeypatch.setattr(DecisionStore, 'public_state', read_only)
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    path = root + f'/assistant/tasks/{task_id}/confirm-plan'
    with TestClient(create_app(fake_default_agent), headers=headers) as client:
        if scenario == 'busy':
            busy = client.post(path, json={'planRevision': 1})
            assert busy.status_code == 409 and busy.json()['code'] == 'storage_busy'
            assert not dispatched
            assert store.get_task(pid, task_id)['pendingModelTurnId'] == str(execution_id)
            monkeypatch.setattr(DecisionStore, 'public_state', public_state)

        for _ in range(2):
            response = client.post(path, json={'planRevision': 1})
            if scenario == 'dispatched':
                assert response.status_code == 409 and response.json()['code'] == 'continuation_status_unknown'
                assert not dispatched
            else:
                assert response.status_code == 200, response.text
                assert frames(response)[-1]['conversation']['tasks'][0]['stage'] == 'completed'
                assert dispatched == [execution_id]


@pytest.mark.parametrize(('language', 'detail'), [
    ('zh-CN', '计划执行已受理，请查询原执行片段。'),
    ('en-US', 'Plan execution has already been accepted. Check the original execution segment.'),
])
def test_plan_claim_race_reports_accepted_execution(fake_default_agent, monkeypatch, language, detail):
    headers, root, pid, task_id, _, cid, store = begin_answer_continuation(fake_default_agent, 'ask')
    store.save_plan(pid, cid, UpdatePlanInput(summary='Inspect', steps=['Inspect']))
    store.finalize_segment(pid, cid, reply_text='Inspect', segment_status='complete')
    claim = DecisionStore.claim_plan_execution

    def competing_claim(self, *args, **kwargs):
        result = claim(self, *args, **kwargs)
        if kwargs.get('inspect_only'):
            assert claim(self, *args)['state'] == 'claimed'
        return result

    monkeypatch.setattr(DecisionStore, 'claim_plan_execution', competing_claim)
    with TestClient(create_app(fake_default_agent), headers=headers) as client:
        response = client.post(root + f'/assistant/tasks/{task_id}/confirm-plan',
                               json={'planRevision': 1}, headers={'Accept-Language': language})
        assert response.status_code == 409
        assert response.json()['code'] == 'plan_execution_already_claimed'
        assert response.json()['detail'] == detail


def test_unknown_continuation_dispatch_is_never_resubmitted(fake_default_agent, monkeypatch):
    headers = session_headers()
    with TestClient(create_app(fake_default_agent), headers=headers) as client:
        pid, root = open_project(client, 'Unknown continuation')
        asked = ask_turn(client, root, 'Plan')
        answer = submit_answer(client, root, asked['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
    store = DecisionStore(CreationProjects(fake_default_agent))
    continuation_id = UUID(answer['continuationId'])
    store.claim_continuation(UUID(pid), headers['X-OpenDirector-Session'], continuation_id)
    store.mark_model_dispatched(UUID(pid), UUID(answer['task']['taskId']), continuation_id)

    async def unexpected_stream(*args):
        pytest.fail('Unknown submission must not dispatch again')
        yield

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', unexpected_stream)
    with TestClient(create_app(fake_default_agent), headers=headers) as client:
        rejected = client.post(root + f'/assistant/continuations/{continuation_id}', headers={'Accept-Language': 'en-US'})
        assert rejected.status_code == 409 and rejected.json()['code'] == 'continuation_status_unknown'
        assert rejected.json()['detail'] == 'Verify the status of the previous operation before running a revised plan.'
        assert read_decision(client, root, asked['decisions'][0]['requestId'])['status'] == 'status_unknown'


@pytest.mark.parametrize('segment', ['continuation', 'execution'])
def test_reads_during_launch_and_concurrent_replays_preserve_one_segment(tmp_path, monkeypatch, segment):
    configured_agent = LocalProjects(tmp_path)
    configs = ModelConfigs(tmp_path)
    model = configs.save('agent', 'http://models.test/v1', 'demo', '', auth_mode='none')
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)
    launch_entered, release_launch = threading.Event(), threading.Event()
    runtime_entered, release_runtime = threading.Event(), threading.Event()
    replay_attached = threading.Event()
    segment_runs = []

    async def stream(runtimes, run):
        gateway = ToolGateway(runtimes.business, run)
        try:
            if run.task_stage == 'planning':
                if segment == 'continuation':
                    yield await ask_event(gateway, 'ask')
                else:
                    saved = await gateway.call('plan', 'update_plan', {
                        'summary': 'Write a storyboard', 'steps': ['Write notes'],
                    })
                    assert saved.error is None
                    yield {'type': 'task', 'task': saved.value['task']}
                return
            assert run.config['id'] == replacement['id']
            segment_runs.append(run.turn_id)
            yield {'type': 'delta', 'text': 'Starting'}
            runtime_entered.set()
            assert await asyncio.to_thread(release_runtime.wait, 10)
            if run.task_stage == 'resuming':
                saved = await gateway.call('plan', 'update_plan', {
                    'summary': '8 seconds', 'steps': ['Write notes'],
                })
                assert saved.error is None
                yield {'type': 'task', 'task': saved.value['task']}
            else:
                operation = run.current_plan['steps'][0]['operationId']
                result = await gateway.call(f'cli:{operation}', 'execute_command', {
                    'type': 'asset.writeText', 'payload': {'name': 'notes.md', 'text': 'Storyboard'},
                })
                assert result.error is None
                yield {'type': 'delta', 'text': 'Done'}
        finally:
            await gateway.close()

    update = agent.Conversations.update

    def pause_begin(self, *args, **kwargs):
        if kwargs.get('begin_segment') is not None:
            launch_entered.set()
            assert release_launch.wait(10)
        return update(self, *args, **kwargs)

    follow = agent.RunEvents.follow
    follow_count = 0

    async def observe_follow(self, *args, **kwargs):
        nonlocal follow_count
        follow_count += 1
        if follow_count == 3:
            replay_attached.set()
        async for event in follow(self, *args, **kwargs):
            yield event

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Concurrent segment')
        asked = ask_turn(client, root, 'Plan', modelId=model['id'])
        configs.delete(model['id'])
        replacement = configs.save('agent', 'http://models.test/v1', 'demo', '', auth_mode='none')
        assert replacement['id'] != model['id']
        loop_thread = client.portal.call(threading.get_ident)
        read_threads = set()
        read_configs = ModelConfigs._read

        def observe_read(self):
            read_threads.add(threading.get_ident())
            return read_configs(self)

        monkeypatch.setattr(ModelConfigs, '_read', observe_read)
        task_id = asked['tasks'][0]['taskId']
        if segment == 'continuation':
            answer = submit_answer(client, root, asked['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
            url, body = root + f"/assistant/continuations/{answer['continuationId']}", None
            segment_id = UUID(answer['continuationId'])
            stage = 'resuming'
        else:
            url, body = root + f'/assistant/tasks/{task_id}/confirm-plan', {'planRevision': 1}
            segment_id = uuid5(UUID(task_id), 'execute:1')
            stage = 'executing'
        monkeypatch.setattr(agent.Conversations, 'update', pause_begin)
        monkeypatch.setattr(agent.RunEvents, 'follow', observe_follow)
        draft_entered, release_draft = threading.Event(), threading.Event()
        public_state = DecisionStore.public_state

        def pause_draft(self, *args, **kwargs):
            if not draft_entered.is_set():
                draft_entered.set()
                assert release_draft.wait(10)
            return public_state(self, *args, **kwargs)

        monkeypatch.setattr(DecisionStore, 'public_state', pause_draft)
        with ThreadPoolExecutor() as pool:
            saving = pool.submit(client.put, root + '/assistant/draft', json={
                'conversationId': asked['conversationId'], 'draft': 'First draft', 'thinking': 'high',
            })
            try:
                assert draft_entered.wait(5)
                first = pool.submit(client.post, url, json=body)
                assert launch_entered.wait(5)
                release_draft.set()
                early = saving.result(timeout=5)
                assert early.status_code == 200
                assert early.json()['tasks'][0]['stage'] == stage
                draft = client.put(root + '/assistant/draft', json={
                    'conversationId': asked['conversationId'], 'draft': 'Keep this draft', 'thinking': 'high',
                })
                assert draft.status_code == 200
                assert draft.json()['tasks'][0]['stage'] == stage
                task = DecisionStore(CreationProjects(configured_agent)).get_task(UUID(pid), task_id)
                assert task['pendingModelTurnId'] == str(segment_id)
                read = pool.submit(client.get, root + '/assistant')
                release_launch.set()
                assert runtime_entered.wait(5)
                current = read.result(timeout=5).json()
                assert current['activeTurnId'] == str(segment_id)
                assert current['tasks'][0]['stage'] == stage
                replay = pool.submit(client.post, url, json=body)
                viewer = pool.submit(client.get, root + f'/assistant/turns/{segment_id}/events',
                                     headers={'X-OpenDirector-Client-Partition': str(uuid4())})
                assert replay_attached.wait(5)
                assert segment_runs == [segment_id]
                other_task = client.post(root + f'/assistant/tasks/{uuid4()}/confirm-plan', json={'planRevision': 1})
                assert other_task.status_code == 409 and other_task.json()['code'] == 'project_assistant_busy'
            finally:
                release_draft.set()
                release_launch.set()
                release_runtime.set()
            first_events = frames(first.result(timeout=10))
            replay_events = frames(replay.result(timeout=10))
        assert read_threads and loop_thread not in read_threads
        assert first_events == replay_events
        observed = frames(viewer.result(timeout=10))
        assert [event['type'] for event in observed] == [event['type'] for event in first_events]
        for event in observed:
            if event.get('conversation'):
                assert event['conversation']['draft'] == ''
                assert event['conversation']['thinking'] == 'auto'
        assert observed[-1]['conversation']['messages'] == first_events[-1]['conversation']['messages']
        assert first_events[-1]['error'] is None
        assert first_events[-1]['conversation']['draft'] == 'Keep this draft'
        completed = frames(client.post(url, json=body))
        assert [event['type'] for event in completed] == ['end']
        assert completed[-1]['error'] is None and segment_runs == [segment_id]
        assert len(client.get(root).json()['assets']) == (1 if segment == 'execution' else 0)


def test_plan_confirmation_and_adjustment_require_current_editing_conversation(configured_agent, monkeypatch):
    async def plan_stream(runtimes, run):
        saved = runtimes.business.decisions.save_plan(
            run.project_id, run.turn_id, UpdatePlanInput(summary='Plan', steps=['Write notes']),
        )
        yield {'type': 'task', 'task': saved['task']}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', plan_stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Plan ownership')
        asked = ask_turn(client, root, 'Plan')
        task = asked['tasks'][0]
        payload = {'planRevision': task['planRevision']}
        urls = [root + f"/assistant/tasks/{task['taskId']}/{operation}" for operation in ('confirm-plan', 'adjust-plan')]
        preview_headers = {**session_headers(), 'X-OpenDirector-Allow-Preview': 'true'}
        preview = client.post(root + '/open-canvas', headers=preview_headers)
        assert preview.status_code == 200 and preview.json()['editing']['mode'] == 'preview'
        for url in urls:
            assert client.post(url, json=payload, headers=preview_headers).status_code == 409
        assert client.get(root + '/assistant').json()['tasks'][0]['confirmedPlanRevision'] is None
        assert client.post(root + '/assistant/conversations', json={'id': str(uuid4())}).status_code == 200
        for url in urls:
            rejected = client.post(url, json=payload)
            assert rejected.status_code == 409 and rejected.json()['code'] == 'task_conversation_changed'
        assert client.post(root + f"/assistant/conversations/{asked['conversationId']}/activate").status_code == 200
        assert client.get(root + '/assistant').json()['tasks'][0]['stage'] == 'waiting_confirmation'


@pytest.mark.parametrize('runtime', ['jiuwenswarm', 'antigravity'])
@pytest.mark.parametrize('language, expected', [
    ('zh-CN', '当前 Agent 运行时暂不支持询问模式。'),
    ('en-US', 'This Agent runtime does not support Ask mode. Choose a runtime that supports Ask mode.'),
])
def test_unsupported_ask_runtime_is_localized_without_starting_a_turn(fake_default_agent, runtime, language, expected):
    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Unsupported runtime')
        response = client.post(root + '/assistant/turns', headers={'Accept-Language': language}, json={
            'id': str(uuid4()), 'runtime': runtime, 'mode': 'ask', 'text': 'Plan',
        })
        assert response.status_code == 409 and response.json()['code'] == 'ask_mode_runtime_unsupported'
        assert response.json()['detail'] == expected
        current = client.get(root + '/assistant').json()
        assert current['messages'] == [] and not current.get('tasks')


@pytest.mark.parametrize('mode', ['auto', 'ask'])
def test_reply_finishes_during_canvas_publication(fake_default_agent, monkeypatch, mode):
    started, publishing, waiting = threading.Event(), threading.Event(), threading.Event()

    async def stream(runtimes, run):
        started.set()
        assert await asyncio.to_thread(publishing.wait, 5)
        yield {'type': 'delta', 'text': 'Saved reply'}

    def pause(self, stage):
        if stage == 'bundle_written':
            lock = self._publication_lock(UUID(pid))
            acquire = lock.acquire

            def observe(*args, **kwargs):
                if kwargs.get('timeout') != 0:
                    waiting.set()
                try:
                    return acquire(*args, **kwargs)
                except Timeout:
                    waiting.set()
                    raise

            monkeypatch.setattr(lock, 'acquire', observe)
            publishing.set()
            assert waiting.wait(5)

    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Finish during publication')
        if mode == 'auto':
            ask_turn(client, root, 'Prior task')
        monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
        monkeypatch.setattr(CreationProjects, '_checkpoint', pause)
        command = {'type': 'canvas.show', 'commandId': str(uuid4()), 'projectId': pid, 'payload': {'item': {
            'id': str(uuid4()), 'projectId': pid, 'kind': 'text', 'title': 'Writing', 'binding': {'role': 'empty'}}}}
        with ThreadPoolExecutor() as pool:
            running = pool.submit(client.post, root + '/assistant/turns', json={
                'id': str(uuid4()), 'mode': mode, 'text': 'Reply',
            })
            assert started.wait(5)
            assert client.post(root + '/commands', json=command).json()['status'] == 'applied'
            end = frames(running.result(timeout=10))[-1]
        assert end['error'] is None
        saved = client.get(root + '/assistant').json()
        assert saved['messages'][-1]['text'] == 'Saved reply'
        assert saved['messages'][-1]['status'] == 'complete'
        assert saved['tasks'][0]['stage'] == ('completed' if mode == 'ask' else 'waiting_input')


def test_finalize_timeout_preserves_reply_and_stops_handoff(configured_agent, monkeypatch):
    started, release = threading.Event(), threading.Event()

    async def stream(runtimes, run):
        started.set()
        assert await asyncio.to_thread(release.wait, 5)
        yield {'type': 'delta', 'text': 'Original reply'}

    def timeout(*args, **kwargs):
        raise Timeout('publication.lock')

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(DecisionStore, 'finalize_segment', timeout)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Finish timeout')
        first, second = str(uuid4()), str(uuid4())
        with ThreadPoolExecutor() as pool:
            running = pool.submit(client.post, root + '/assistant/turns', json={
                'id': first, 'mode': 'ask', 'text': 'Reply',
            })
            assert started.wait(5)
            queued = client.post(root + '/assistant/messages', json={'id': second, 'text': 'Later'})
            release.set()
            assert queued.status_code == 202
            ends = [e for e in frames(running.result(timeout=10)) if e['type'] == 'end']
        assert len(ends) == 1 and ends[0]['error'] and ends[0]['nextTurnId'] is None
        _, reply, pending = client.get(root + '/assistant').json()['messages']
        assert reply['text'] == 'Original reply' and reply['status'] == 'interrupted'
        assert reply['errorCode'] == 'storage_busy' and reply['error'] == ends[0]['error']
        assert pending['id'] == second and pending['status'] == 'queued'


def test_decision_reads_remain_available_during_canvas_publication(fake_default_agent, monkeypatch):
    journaled, resume = threading.Event(), threading.Event()

    def pause(self, stage):
        if stage == 'bundle_written':
            journaled.set()
            assert resume.wait(10)

    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Decision read during publication')
        saved = ask_turn(client, root, 'Plan')
        decision = saved['decisions'][0]
        file = next(fake_default_agent.repository.glob('**/agent-runs/decisions.json'))
        original = file.read_bytes()
        monkeypatch.setattr(CreationProjects, '_checkpoint', pause)
        command = {'type': 'canvas.show', 'commandId': str(uuid4()), 'projectId': pid, 'payload': {'item': {
            'id': str(uuid4()), 'projectId': pid, 'kind': 'text', 'title': 'Writing', 'binding': {'role': 'empty'}}}}
        with ThreadPoolExecutor() as pool:
            publication = pool.submit(client.post, root + '/commands', json=command)
            try:
                assert journaled.wait(5)
                response = client.get(root + '/assistant')
                assert response.status_code == 200, response.text
                assert response.json() == saved
                assert file.read_bytes() == original
                refused = client.post(root + f"/assistant/decisions/{decision['requestId']}/answers", json={
                    'answers': [{'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['8s']}],
                })
                assert refused.status_code == 409 and refused.json()['code'] == 'storage_busy'
                assert file.read_bytes() == original
            finally:
                resume.set()
            assert publication.result(timeout=5).json()['status'] == 'applied'
        assert client.get(root + '/assistant').json() == saved


@pytest.mark.parametrize('endpoint', ['turns', 'messages'])
def test_revision_after_segment_keeps_the_followup_plan(configured_agent, monkeypatch, endpoint):
    task_id, followup = str(uuid4()), str(uuid4())
    waiting = threading.Event()

    async def stream(runtimes, run):
        gateway = ToolGateway(runtimes.business, run)
        try:
            if str(run.turn_id) == followup:
                yield await ask_event(gateway, 'duration')
                waiting.set()
                await asyncio.Event().wait()
            elif run.task_stage == 'executing':
                step = run.current_plan['steps'][0]
                result = await gateway.call(f"cli:{step['operationId']}", 'complete_step', {
                    'stepId': step['id'], 'summary': 'Inspected',
                })
                assert result.error is None
            else:
                result = await gateway.call('plan', 'update_plan', {
                    'summary': 'Inspect sources', 'steps': [{'content': 'Inspect', 'kind': 'inspection'}],
                })
                assert result.error is None
                yield {'type': 'task', 'task': result.value['task']}
            yield {'type': 'delta', 'text': 'Done'}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Revise a resumed follow-up')
        path = root + '/assistant'
        ask_turn(client, root, 'Plan', turn_id=task_id)
        with ThreadPoolExecutor() as pool:
            response = pool.submit(ask_turn, client, root, 'Refine', turn_id=followup)
            try:
                assert waiting.wait(5)
            finally:
                client.post(path + f'/turns/{followup}/stop')
            stopped = response.result(timeout=10)
        assert stopped['messages'][-1]['status'] == 'stopped'
        question, = stopped['decisions']
        assert question['taskId'] == task_id and question['turnId'] == followup
        saved = submit_answer(client, root, question, 'duration', 'options', selectedOptionIds=['8s'])
        continued = frames(client.post(path + f"/continuations/{saved['continuationId']}"))[-1]
        assert continued['error'] is None
        state = continued['conversation']
        for kind in ('continuation', 'execution'):
            assert state['messages'][-1]['segmentKind'] == kind
            revised = client.post(path + '/' + endpoint, json={
                'id': str(uuid4()), 'mode': 'auto', 'text': 'Replace', 'revisionOf': followup,
                'expectedRevision': state['revision'],
            })
            if endpoint == 'turns':
                assert frames(revised)[-1]['error']
            else:
                assert revised.status_code == 409
            assert client.get(path).json()['revision'] == state['revision']
            if kind == 'continuation':
                completed = frames(client.post(path + f'/tasks/{task_id}/confirm-plan',
                                               json={'planRevision': state['tasks'][0]['planRevision']}))[-1]
                assert completed['error'] is None
                state = completed['conversation']
                assert state['tasks'][0]['stage'] == 'completed'


async def note_stream(runtimes, run, *, partial=False):
    if run.on_dispatched:
        await run.on_dispatched()
    gateway = ToolGateway(runtimes.business, run)
    try:
        if run.current_plan:
            operation = run.current_plan['steps'][0]['operationId']
            result = await gateway.call(f'cli:{operation}', 'execute_command', {
                'type': 'asset.writeText', 'payload': {'name': 'notes.md', 'text': 'Storyboard'},
            })
            assert result.error is None
            yield {'type': 'delta', 'text': 'Done'}
        else:
            steps = ['Write notes', 'Write ending'] if partial else ['Write notes']
            result = await gateway.call('plan', 'update_plan', {'summary': 'Storyboard', 'steps': steps})
            assert result.error is None
            yield {'type': 'task', 'task': result.value['task']}
    finally:
        await gateway.close()


@pytest.mark.parametrize('action', ['confirm-plan', 'adjust-plan'])
@pytest.mark.parametrize('reason', ['deleted', 'renamed', 'auto-renamed', 'messages', 'turns'])
def test_stale_plan_rejects_mutations(configured_agent, monkeypatch, reason, action):
    def timeout(*args, **kwargs):
        raise Timeout('publication.lock')

    async def auto_followup(runtimes, run):
        gateway = ToolGateway(runtimes.business, run)
        plan = {'summary': 'Storyboard', 'steps': ['Write notes', 'Review']}
        try:
            saved = await gateway.call('plan', 'update_plan', plan)
            assert saved.error is None, saved.error
            task = saved.value['task']
            if run.task_stage == 'running':
                operation = task['plan']['steps'][0]['operationId']
                written = await gateway.call(f'cli:{operation}', 'execute_command', {
                    'type': 'asset.writeText', 'payload': {'name': 'notes.md', 'text': 'Storyboard'},
                })
                assert written.error is None
                yield await ask_event(gateway, 'ask', plan=plan)
            else:
                yield {'type': 'task', 'task': task}
        finally:
            await gateway.close()

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', note_stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Stale plan')
        api = root + '/assistant'
        if reason in {'deleted', 'renamed', 'auto-renamed'}:
            asset = write_script(client, pid, root)
            if reason == 'auto-renamed':
                monkeypatch.setattr(agent.AgentRuntimes, 'stream', auto_followup)
                asked = ask_turn(client, root, 'Plan', mode='auto', assets=[asset])
                saved = submit_answer(client, root, asked['decisions'][0], 'duration', 'custom', customText='12s')
                result = client.post(api + f"/continuations/{saved['continuationId']}")
                task, = frames(result)[-1]['conversation']['tasks']
                assert task['stage'] == 'waiting_confirmation'
                assert task['acceptedReceipts'] == asked['tasks'][0]['acceptedReceipts']
                assert task['plan']['steps'][0]['status'] == 'completed'
            else:
                task, = ask_turn(client, root, 'Plan', assets=[asset])['tasks']
            if reason == 'deleted':
                delete_script(client, pid, root, asset)
            else:
                rename_script(client, pid, root, asset)
        else:
            with monkeypatch.context() as patch:
                patch.setattr(DecisionStore, 'finalize_segment', timeout)
                response = client.post(api + '/turns', json={'id': str(uuid4()), 'mode': 'ask', 'text': 'Plan'})
                assert frames(response)[-1]['error']
            current = client.get(api).json()
            task, = current['tasks']
            revised = client.post(api + '/' + reason, json={
                'id': str(uuid4()), 'mode': 'ask', 'text': 'Replace', 'revisionOf': task['taskId'],
                'expectedRevision': current['revision'],
            })
            assert frames(revised)[-1]['error'] is None
        before = client.get(root).json()['assets']
        result = client.post(api + f"/tasks/{task['taskId']}/{action}", json={'planRevision': task['planRevision']})
        assert result.status_code == 409 and result.json()['code'] == 'plan_revision_stale'
        assert client.get(root).json()['assets'] == before


def test_completed_plan_replays_after_reference_deletion(configured_agent, monkeypatch):
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', note_stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Completed plan')
        asset = write_script(client, pid, root)
        task, = ask_turn(client, root, 'Plan', assets=[asset])['tasks']
        confirm = root + f"/assistant/tasks/{task['taskId']}/confirm-plan"
        first = frames(client.post(confirm, json={'planRevision': 1}))[-1]
        assert first['error'] is None
        delete_script(client, pid, root, asset)
        replay, = frames(client.post(confirm, json={'planRevision': 1}))
        assert replay['type'] == 'end' and replay['error'] is None
        assert replay['conversation']['tasks'][0]['acceptedReceipts'] == first['conversation']['tasks'][0]['acceptedReceipts']
        assert len(client.get(root).json()['assets']) == 1


@pytest.mark.parametrize('dispatched', [False, True])
def test_restart_before_plan_change(configured_agent, monkeypatch, dispatched):
    headers = session_headers()
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', note_stream)
    with TestClient(create_app(configured_agent), headers=headers) as client:
        pid, root = open_project(client, 'Restart before plan change')
        task_id = UUID(ask_turn(client, root, 'Plan')['tasks'][0]['taskId'])
    store = DecisionStore(CreationProjects(configured_agent))
    claim = store.claim_plan_execution(
        UUID(pid), headers['X-OpenDirector-Session'], task_id, agent.PlanConfirmInput(planRevision=1),
    )
    if dispatched:
        store.mark_model_dispatched(UUID(pid), task_id, UUID(claim['continuationId']))

    async def revise(runtimes, run):
        assert run.current_plan['revision'] == 1
        saved = runtimes.business.decisions.save_plan(run.project_id, run.turn_id, UpdatePlanInput(summary='Revised'))
        yield {'type': 'task', 'task': saved['task']}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', revise)
    with TestClient(create_app(LocalProjects(configured_agent.repository)), headers=headers) as client:
        assert client.post(root + '/open').status_code == 200
        path = root + f'/assistant/tasks/{task_id}'
        if dispatched:
            result = client.post(path + '/adjust-plan', json={'planRevision': 1})
            assert result.status_code == 409 and result.json()['code'] == 'continuation_status_unknown'
        else:
            revised, = ask_turn(client, root, 'Revise')['tasks']
            assert revised['taskId'] == str(task_id) and revised['planRevision'] == 2
            result = client.post(path + '/confirm-plan', json={'planRevision': 1})
            assert result.status_code == 409 and result.json()['code'] == 'plan_revision_stale'


def test_adjust_after_live_write(configured_agent, monkeypatch):
    written, release = threading.Event(), threading.Event()

    async def stream(runtimes, run):
        async for event in note_stream(runtimes, run):
            if run.on_dispatched:
                written.set()
                assert await asyncio.to_thread(release.wait, 10)
            yield event

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        _, root = open_project(client, 'Adjust after write')
        task, = ask_turn(client, root, 'Plan')['tasks']
        path = root + f"/assistant/tasks/{task['taskId']}"
        with ThreadPoolExecutor() as pool:
            request = pool.submit(client.post, path + '/confirm-plan', json={'planRevision': 1})
            try:
                assert written.wait(5)
                adjusted = client.post(path + '/adjust-plan', json={'planRevision': 1}).json()['task']
            finally:
                release.set()
            assert frames(request.result(timeout=10))[-1]['error'] is None
        for saved in (adjusted, client.get(root + '/assistant').json()['tasks'][0]):
            assert saved['planRevision'] == 2 and len(saved['acceptedReceipts']) == 1
            assert saved['plan']['steps'][0]['status'] == 'completed'
        assert len(client.get(root).json()['assets']) == 1


@pytest.fixture
def assistant_hosts(fake_default_agent, monkeypatch):
    repo = fake_default_agent.repository
    owner = create_app(fake_default_agent)
    with monkeypatch.context() as env:
        env.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(repo / 'desktop-data' / 'local-inference'))
        peer = create_app(LocalProjects(repo))
    return owner, peer


@pytest.mark.parametrize('segment', ['continuation', 'execution'])
@pytest.mark.parametrize('dispatched', [False, True])
def test_peer_cannot_interrupt_live_segment(fake_default_agent, assistant_hosts, monkeypatch, segment, dispatched):
    repo = fake_default_agent.repository
    owner, peer = assistant_hosts
    entered, release = threading.Event(), threading.Event()
    runs = []

    async def pause_dispatch(runtimes, run):
        runs.append(str(run.turn_id))
        if len(runs) == 1:
            if dispatched:
                await run.on_dispatched()
            entered.set()
            assert await asyncio.to_thread(release.wait, 15)
        async for event in note_stream(runtimes, run):
            yield event

    def assert_busy(response):
        assert response.status_code == 409 and response.json()['code'] == 'project_assistant_busy', response.text

    with TestClient(owner, headers=session_headers()) as a, TestClient(peer, headers=session_headers()) as b:
        _, root = open_project(a, 'Live segment')
        api = root + '/assistant'
        if segment == 'execution':
            monkeypatch.setattr(agent.AgentRuntimes, 'stream', note_stream)
        asked = ask_turn(a, root, 'Plan')
        conversation_id = asked['conversationId']
        conversation = api + '/conversations/' + conversation_id
        task_id = asked['tasks'][0]['taskId']
        confirm = api + f'/tasks/{task_id}/confirm-plan'
        if segment == 'continuation':
            answer = submit_answer(a, root, asked['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
            url, body = api + '/continuations/' + answer['continuationId'], None
        else:
            url, body = confirm, {'planRevision': 1}
        monkeypatch.setattr(agent.AgentRuntimes, 'stream', pause_dispatch)
        decisions = next(repo.glob('**/agent-runs/decisions.json'))
        with ThreadPoolExecutor() as pool:
            request = pool.submit(a.post, url, json=body)
            try:
                assert entered.wait(5)
                before = decisions.read_bytes()
                saved = json.loads(before)['tasks'][task_id]
                assert saved.get('pendingModelTurnId') == (None if dispatched else runs[0])
                preview = b.post(root + '/open-canvas', headers={'X-OpenDirector-Allow-Preview': 'true'})
                assert preview.json()['editing']['mode'] == 'preview'
                for path in (api, conversation):
                    view = b.get(path).json()
                    assert view['tasks'][0]['stage'] == saved['stage']
                    assert view['messages'][-1]['status'] == 'streaming'
                    assert 'activeTurnId' not in view
                    assert decisions.read_bytes() == before
                assert b.get(conversation + '/trace').json()['turns'][-1]['status'] == 'streaming'
                assert b.get(f'{api}/traces/{runs[0]}/model?cursor=').headers['X-Trace-Running'] == '1'
                assert b.post(root + '/edit-session').json()['mode'] == 'edit'
                assert b.post(conversation + '/activate').status_code == 200
                assert decisions.read_bytes() == before
                assert_busy(b.post(url, json=body))
                assert_busy(b.post(confirm, json={'planRevision': 2}))
                assert_busy(b.post(api + f'/continuations/{uuid4()}'))
                for endpoint in ('messages', 'turns'):
                    assert_busy(b.post(api + '/' + endpoint, json={
                        'id': str(uuid4()), 'text': 'Next', 'runtime': 'default', 'mode': 'ask',
                        'conversationId': conversation_id,
                    }))
                stop = api + f'/turns/{runs[0]}/stop'
                assert_busy(b.post(stop))
                assert_busy(b.post(stop, params={'conversationId': conversation_id}))
                assert_busy(b.delete(conversation))
                assert decisions.read_bytes() == before
            finally:
                release.set()
            end = frames(request.result(timeout=10))[-1]
        assert end['error'] is None
        expected = 'completed' if segment == 'execution' else 'waiting_confirmation'
        assert end['conversation']['tasks'][0]['stage'] == expected
        replay = frames(b.post(url, json=body))
        assert [event['type'] for event in replay] == ['end']
        assert replay[0]['error'] is None and len(runs) == 1
        assert len(b.get(root).json()['assets']) == (1 if segment == 'execution' else 0)


def test_stopping_segment_retains_dispatched_write_until_receipt(configured_agent, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    begin = DecisionStore.begin_pending_write

    def pause_write(self, *args, **kwargs):
        begin(self, *args, **kwargs)
        entered.set()
        assert release.wait(15)

    monkeypatch.setattr(DecisionStore, 'begin_pending_write', pause_write)
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', note_stream)
    repo = configured_agent.repository
    headers = session_headers()
    with TestClient(create_app(configured_agent), headers=headers) as client:
        _, root = open_project(client, 'Stopping segment')
        api = root + '/assistant'
        asked = ask_turn(client, root, 'Plan')
        task_id = asked['tasks'][0]['taskId']
        turn_id = uuid5(UUID(task_id), 'execute:1')
        decisions = next(repo.glob('**/agent-runs/decisions.json'))

        def task():
            return json.loads(decisions.read_bytes())['tasks'][task_id]

        with ThreadPoolExecutor() as pool:
            request = pool.submit(client.post, api + f'/tasks/{task_id}/confirm-plan', json={'planRevision': 1})
            try:
                assert entered.wait(5)
                pending = task()['pendingWrites']
                assert [item['dispatchState'] for item in pending] == ['dispatched']
                stop = client.post(api + f'/turns/{turn_id}/stop', params={'conversationId': asked['conversationId']})
                assert stop.json()['pending']
                assert client.get(api).status_code == 200
                assert task()['pendingWrites'] == pending
                assert client.post(api + f"/conversations/{asked['conversationId']}/activate").status_code == 200
                assert task()['pendingWrites'] == pending
            finally:
                release.set()
            assert frames(request.result(timeout=10))[-1]['error'] is None
    with TestClient(create_app(LocalProjects(repo)), headers=headers) as reopened:
        saved = reopened.get(api).json()['tasks'][0]
        assert saved['stage'] == saved['plan']['steps'][0]['status'] == 'completed'
        persisted = task()
        assert not persisted['pendingWrites']
        assert [item['receipt']['status'] for item in persisted['acceptedReceipts']] == ['applied']
        assert len(reopened.get(root).json()['assets']) == 1


def _exit_before_agent_receipt(repo, headers, confirm):
    def exit_after_commit(*args, **kwargs):
        os._exit(42)

    with pytest.MonkeyPatch.context() as patch:
        projects = configure_agent(repo, patch)
        patch.setattr(agent.AgentRuntimes, 'stream', note_stream)
        patch.setattr(DecisionStore, 'record_accepted_receipt', exit_after_commit)
        with TestClient(create_app(projects), headers=headers) as client:
            client.post(confirm, json={'planRevision': 1})


@pytest.mark.parametrize('partial', [False, True])
def test_reopen_after_process_exit_between_project_and_agent_receipts(configured_agent, monkeypatch, partial):
    repo = configured_agent.repository
    headers = session_headers()
    observed = []

    async def stream(runtimes, run):
        if run.on_dispatched:
            await run.on_dispatched()
            observed.append([step['status'] for step in run.current_plan['steps']])
            yield {'type': 'delta', 'text': 'Inspect'}
            return
        async for event in note_stream(runtimes, run, partial=partial):
            yield event

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=headers) as client:
        _, root = open_project(client, 'Interrupted after commit')
        asked = ask_turn(client, root, 'Plan')
    api = root + '/assistant'
    task_id = asked['tasks'][0]['taskId']
    confirm = api + f'/tasks/{task_id}/confirm-plan'
    worker = multiprocessing.get_context('spawn').Process(
        target=_exit_before_agent_receipt, args=(repo, headers, confirm),
    )
    worker.start()
    worker.join(30)
    if worker.is_alive():
        worker.terminate()
        worker.join()
    assert worker.exitcode == 42
    decisions = next(repo.glob('**/agent-runs/decisions.json'))
    original = decisions.read_bytes()
    pending, = json.loads(original)['tasks'][task_id]['pendingWrites']
    assert pending['dispatchState'] == 'dispatched'

    with TestClient(create_app(LocalProjects(repo)), headers=headers) as client:
        assert client.post(root + '/open').status_code == 200
        conversation = api + '/conversations/' + asked['conversationId']
        for method, path in [('GET', api), ('GET', conversation), ('POST', conversation + '/activate')]:
            view = client.request(method, path).json()
            assert not view.get('activeTurnId') and view['messages'][-1]['status'] == 'interrupted'
            task, = view['tasks']
            assert task['stage'] == ('status_unknown' if partial else 'completed')
            assert task['plan']['steps'][0]['status'] == 'completed'
            assert not task['pendingWrites']
            entry, = task['acceptedReceipts']
            assert entry['commandId'] == pending['commandId'] and entry['receipt']['status'] == 'applied'
            assert decisions.read_bytes() == original
        if partial:
            adjusted = client.post(api + f'/tasks/{task_id}/adjust-plan', json={'planRevision': 1}).json()['task']
            for saved in (adjusted, client.get(api).json()['tasks'][0]):
                assert saved['planRevision'] == 2 and saved['acceptedReceipts'] == [entry]
                assert [step['status'] for step in saved['plan']['steps']] == ['completed', 'pending']
            assert frames(client.post(confirm, json={'planRevision': 2}))[-1]['error'] is None
            assert observed == [['completed', 'pending']]
            assert len(client.get(root).json()['assets']) == 1
            return
        replay = frames(client.post(confirm, json={'planRevision': 1}))
        assert [event['type'] for event in replay] == ['end']
        assert json.loads(decisions.read_bytes())['tasks'][task_id]['acceptedReceipts'] == [entry]
        assert len(client.get(root).json()['assets']) == 1


def test_peer_tracks_retried_segment_before_a_later_reply(assistant_hosts, monkeypatch):
    owner, peer = assistant_hosts
    entered, release = threading.Event(), threading.Event()

    async def stream(runtimes, run):
        if run.mode == 'auto':
            yield {'type': 'delta', 'text': 'Unrelated reply'}
        elif not retry:
            raise FileNotFoundError('Model failed to start')
        else:
            entered.set()
            assert await asyncio.to_thread(release.wait, 15)
            async for event in note_stream(runtimes, run):
                yield event

    with TestClient(owner, headers=session_headers()) as a, TestClient(peer, headers=session_headers()) as b:
        _, root = open_project(a, 'Retry an earlier segment')
        api = root + '/assistant'
        asked = ask_turn(a, root, 'Plan')
        answer = submit_answer(a, root, asked['decisions'][0], 'duration', 'options', selectedOptionIds=['8s'])
        url = api + '/continuations/' + answer['continuationId']
        monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
        retry = False
        assert frames(a.post(url))[-1]['conversation']['tasks'][0]['stage'] == 'answer_saved'
        other = a.post(api + '/turns', json={
            'id': str(uuid4()), 'mode': 'auto', 'text': 'Hello', 'runtime': 'default',
            'conversationId': asked['conversationId'],
        })
        assert frames(other)[-1]['error'] is None
        retry = True
        with ThreadPoolExecutor() as pool:
            request = pool.submit(a.post, url)
            try:
                assert entered.wait(5)
                preview = b.post(root + '/open-canvas', headers={'X-OpenDirector-Allow-Preview': 'true'})
                assert preview.json()['editing']['mode'] == 'preview'
                for client in (a, b):
                    view = client.get(api).json()
                    trace = client.get(api + '/conversations/' + asked['conversationId'] + '/trace').json()
                    assert [m['status'] for m in view['messages'] if m['role'] == 'assistant'] == [
                        'complete', 'streaming', 'complete',
                    ]
                    assert [t['status'] for t in trace['turns']] == ['complete', 'streaming', 'complete']
            finally:
                release.set()
            assert frames(request.result(timeout=10))[-1]['error'] is None


def test_saved_answer_reports_busy_until_peer_finishes(assistant_hosts, monkeypatch):
    owner, peer = assistant_hosts
    entered, release = threading.Event(), threading.Event()

    async def stream(runtimes, run):
        async for event in ask_stream(runtimes, run):
            yield event
            if event['type'] == 'decision':
                entered.set()
                assert await asyncio.to_thread(release.wait, 15)

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(owner, headers=session_headers()) as a, TestClient(peer, headers=session_headers()) as b:
        _, root = open_project(a, 'Answer on another host')
        api = root + '/assistant'
        with ThreadPoolExecutor() as pool:
            request = pool.submit(ask_turn, a, root, 'Plan')
            try:
                assert entered.wait(5)
                assert b.post(root + '/edit-session').json()['mode'] == 'edit'
                decision, = b.get(api).json()['decisions']
                saved = submit_answer(b, root, decision, 'duration', 'options', selectedOptionIds=['8s'])
                assert saved['status'] == 'answer_saved' and saved['busy'] is True
                url = api + '/continuations/' + saved['continuationId']
                busy = b.post(url)
                assert busy.status_code == 409 and busy.json()['code'] == 'project_assistant_busy'
            finally:
                release.set()
            assert request.result(timeout=10)['tasks'][0]['stage'] == 'answer_saved'
        replay = submit_answer(b, root, decision, 'duration', 'options', selectedOptionIds=['8s'])
        assert replay['busy'] is False and replay['continuationId'] == saved['continuationId']
        monkeypatch.setattr(agent.AgentRuntimes, 'stream', note_stream)
        assert frames(b.post(url))[-1]['conversation']['tasks'][0]['stage'] == 'waiting_confirmation'

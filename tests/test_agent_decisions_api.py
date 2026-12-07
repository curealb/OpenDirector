"""Ask/Plan HTTP lifecycle using real project storage and controlled runtime streams."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import threading
from uuid import UUID, uuid4, uuid5

from fastapi.testclient import TestClient
import pytest

from opendirector.agent.context import RunContext
from opendirector.agent.decisions import DecisionStore, UpdatePlanInput, step_operation_id
from opendirector.agent.gateway import ToolGateway
from opendirector.agent.references import TurnReference
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector_api import agent
from opendirector_api.main import create_app
from test_assistant_conversations import empty_skills, frames

pytestmark = pytest.mark.cpu


@pytest.fixture
def configured_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)
    config = dict(id=str(uuid4()), modelId='test-model', kind='agent', url='http://models.test/v1',
                  connectionType='api', protocol='openai', authMode='none', apiKey='')
    monkeypatch.setattr(ModelConfigs, 'resolve', lambda *args: dict(config))
    monkeypatch.setattr(ModelConfigs, 'list', lambda self: [dict(config)])
    return LocalProjects(tmp_path)


@pytest.fixture
def fake_default_agent(configured_agent, monkeypatch):
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', ask_stream)
    return configured_agent


async def ask_stream(runtimes, run):
    gateway = ToolGateway(runtimes.business, run)
    try:
        yield await ask_event(gateway, 'cli:ask-1')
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

    async def stream(runtimes, run):
        runs.append(run)
        gateway = ToolGateway(runtimes.business, run)
        try:
            # These are the gateway queries used by project show --summary and
            # CLI operations resolving --turn-reference from conversation history.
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

        # A newer, unrelated user turn must not replace the active task's selection.
        unrelated = frames(client.post(root + '/assistant/turns', json={
            'id': unrelated_id, 'runtime': 'default', 'text': 'Separate discussion', 'assets': [assets[3]['id']],
        }))[-1]
        assert unrelated['error'] is None
        continued = frames(client.post(root + f"/assistant/continuations/{answer['continuationId']}"))[-1]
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
        assert [run.task_stage for run in runs[-2:]] == ['resuming', 'executing']
        for run in runs[-2:]:
            assert str(run.task_id) == task_id
            assert run.turn_references == expected_refs
            assert run.earlier_references == expected_earlier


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
        assert len(runs[2:]) == 3  # Revised turn, continuation, execution; replay launches nothing.
        messages = completed['conversation']['messages']
        assert any(item['id'] == original_id for item in messages)
        assert all(not item.get('sources') for item in messages if item.get('taskId') == revised_id)


@pytest.mark.parametrize(('runtime', 'mode', 'plan_only', 'expected_code'), [
    ('default', 'auto', False, None),
    ('claude', 'auto', False, None),
    ('opencode', 'ask', False, 'plan_confirmation_required'),
    ('claude', 'ask', False, 'plan_confirmation_required'),
    ('default', 'auto', True, 'plan_confirmation_required'),
    ('default', 'ask', False, 'plan_confirmation_required'),
])
def test_only_explicit_planning_locks_writes(fake_default_agent, monkeypatch, runtime, mode, plan_only, expected_code):
    async def stream(runtimes, run):
        gateway = ToolGateway(runtimes.business, run)
        try:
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
        operation = next(event for event in frames(response) if event['type'] == 'tool')
        assert operation.get('code') == expected_code
        assets = client.get(root).json()['assets']
        assert [asset['name'] for asset in assets] == ([] if expected_code else ['notes.md'])


def test_decisions_replay_conflict_version_invalidation_and_draft_isolation(fake_default_agent):
    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Decision Flow')

        # Unsupported runtime for ask mode is rejected explicitly without silent fallback.
        bad_mode = client.post(root + '/assistant/turns', json={
            'id': str(uuid4()),
            'runtime': 'jiuwenswarm',
            'mode': 'ask',
            'text': '帮我做个视频计划',
        })
        assert bad_mode.status_code == 409 and bad_mode.json()['code'] == 'ask_mode_runtime_unsupported'

        # Create a referenced text asset and an unrelated canvas node.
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

        # Save a regular chat draft while the question is waiting_input; answering must NOT overwrite it.
        assert client.put(root + '/assistant/draft', json={
            'conversationId': conv['conversationId'],
            'draft': '用户未发送的普通聊天草稿',
            'skills': ['character-replacement'],
            'runtime': 'default',
        }).status_code == 200

        # Dragging an unrelated canvas node does NOT invalidate the question.
        assert client.post(root + '/commands', json={
            'type': 'canvas.move',
            'projectId': pid,
            'commandId': str(uuid4()),
            'payload': {'items': [{'itemId': unrelated_item_id, 'position': {'x': 300, 'y': 400}}]},
            'expectedVersions': [{'objectType': 'canvas_item', 'id': unrelated_item_id, 'revision': 1}],
        }).status_code == 200
        assert read_decision(client, root, request_id)['status'] == 'waiting_input'

        # Validation rejects mixing custom text with selectedOptionIds.
        mixed = client.post(root + f'/assistant/decisions/{request_id}/answers', json={
            'answers': [{'questionId': 'duration', 'source': 'custom', 'selectedOptionIds': ['8s'], 'customText': '12 秒，最后留 3 秒空镜'}]
        })
        assert mixed.status_code == 422

        # Submit custom answer (without selecting any option).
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

        # Replaying the exact same answer returns the original receipt idempotently.
        ans_replay = client.post(root + f'/assistant/decisions/{request_id}/answers', json=custom_payload)
        assert ans_replay.status_code == 200
        assert (ans_replay.json()['replayed'], ans_replay.json()['continuationId']) == (True, continuation_id)

        # A second tab submitting a different answer gets a 409 conflict and original answer is preserved.
        conflict = client.post(root + f'/assistant/decisions/{request_id}/answers', json={
            'answers': [{'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['15s']}]
        })
        assert conflict.status_code == 409
        assert read_decision(client, root, request_id)['answers'][0]['customText'] == '12 秒，最后留 3 秒空镜'

        # Ordinary chat draft and skills are still untouched!
        current_conv = client.get(root + '/assistant').json()
        assert current_conv['draft'] == '用户未发送的普通聊天草稿'
        assert current_conv['skills'] == ['character-replacement']


def test_version_invalidation_when_referenced_asset_changes(fake_default_agent):
    with TestClient(create_app(fake_default_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Invalidation')
        written = client.post(root + '/commands', json={
            'type': 'asset.writeText',
            'projectId': pid,
            'commandId': str(uuid4()),
            'payload': {'name': 'script.md', 'text': 'v1'},
        }).json()
        asset_id = written['changed'][0]['id']

        conv = ask_turn(client, root, '规划时长', assets=[asset_id])
        request_id = conv['decisions'][0]['requestId']

        # Delete the referenced asset so its version is no longer valid in the project snapshot.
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

        # Submitting an answer now must reject with 409 decision_version_invalidated.
        stale = client.post(root + f'/assistant/decisions/{request_id}/answers', json={
            'answers': [{'questionId': 'duration', 'source': 'options', 'selectedOptionIds': ['8s']}]
        })
        assert stale.status_code == 409
        assert read_decision(client, root, request_id)['status'] == 'invalidated'


def test_fault_injections_restart_after_answer_and_restart_after_business_write(fake_default_agent, monkeypatch):
    """Covers both required fault injections:
    1. Restart after answer saved, before continuation starts -> resumes once, no auto-run on GET.
    2. Restart after business write succeeds, before segment finishes -> recovers from receipt without duplicate write.
    """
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

    # Instance 1: ask question and save answer, then shut down before starting continuation.
    with TestClient(create_app(local), headers=headers) as client1:
        _, root = open_project(client1, 'Fault Recovery')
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

    # Fault 1: Server restarted after answer was saved, before continuation started.
    with TestClient(create_app(local), headers=headers) as client2:
        # Read-only GET must NOT trigger a model run; status stays answer_saved ("已回答，待继续").
        loaded = client2.get(root + '/assistant').json()
        assert continuation_runs == []
        assert loaded['decisions'][0]['status'] == 'answer_saved'
        assert loaded['tasks'][0]['stage'] == 'answer_saved'
        # No user chat message was fabricated.
        assert [m['role'] for m in loaded['messages']] == ['user', 'assistant', 'user', 'assistant']

        assert client2.post(root + '/open').status_code == 200
        continuation_url = root + f'/assistant/continuations/{continuation_id}'
        with monkeypatch.context() as unavailable:
            unavailable.setattr(agent, 'runtime_available', lambda _: False)
            rejected = client2.post(continuation_url, headers={'Accept-Language': 'en-US'})
            assert rejected.status_code == 503
        failed = client2.get(root + '/assistant').json()['decisions'][0]
        assert (failed['status'], failed['errorCode']) == ('resume_failed', 'continuation_resume_failed')
        assert continuation_runs == []
        cont_resp = client2.post(continuation_url)
        assert cont_resp.status_code == 200
        cont_events = frames(cont_resp)
        assert cont_events[-1]['error'] is None
        assert len(continuation_runs) == 1

        # Re-calling the same continuation after completion does NOT run the model a second time.
        cont_again = frames(client2.post(root + f'/assistant/continuations/{continuation_id}'))
        assert cont_again[-1]['error'] is None
        assert len(continuation_runs) == 1

        conv_after_plan = cont_again[-1]['conversation']
        task_state = conv_after_plan['tasks'][0]
        assert task_state['stage'] == 'waiting_confirmation'
        assert task_state['planRevision'] == 2
        assert '12 秒' in task_state['plan']['summary'] and '3 秒空镜' in task_state['plan']['summary']
        # Still zero business assets created before confirmation!
        assert len(client2.get(root).json()['assets']) == 0
        # Still no fabricated user message!
        assert [m['role'] for m in conv_after_plan['messages']] == ['user', 'assistant', 'user', 'assistant', 'assistant']

        # Stale plan revision confirmation is rejected.
        stale_confirm = client2.post(root + f'/assistant/tasks/{turn_id}/confirm-plan', json={'planRevision': 99})
        assert stale_confirm.status_code == 409
        with monkeypatch.context() as unavailable:
            unavailable.setattr(agent, 'runtime_available', lambda _: False)
            unavailable_confirm = client2.post(root + f'/assistant/tasks/{turn_id}/confirm-plan', json={'planRevision': 2})
            assert unavailable_confirm.status_code == 503
        still_ready = client2.get(root + '/assistant').json()['tasks'][0]
        assert still_ready['stage'] == 'waiting_confirmation' and still_ready['confirmedPlanRevision'] is None

        # Fault 2: The first write commits before the task records its receipt.
        exec_resp = client2.post(root + f'/assistant/tasks/{turn_id}/confirm-plan', json={'planRevision': 2})
        assert exec_resp.status_code == 200
        assert len(execution_runs) == 1
        assert len(client2.get(root).json()['assets']) == 1

    # Simulate server restart after the crash and recover/retry confirm-plan.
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
        frames(client.post(root + f"/assistant/continuations/{ans1['continuationId']}"))
        conv1 = client.get(root + '/assistant').json()
        assert len(conv1['tasks']) == 1
        assert conv1['tasks'][0]['taskId'] == t1
        assert conv1['tasks'][0]['planRevision'] == 1
        assert conv1['tasks'][0]['stage'] == 'waiting_confirmation'

        # Follow-up Ask turn on top of Plan v1 must continue the same task, receive Plan v1, and ask a new question.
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

        # Replaying the original /turns request with the same ID must reject without interrupting Plan v1.
        dup_events = frames(client.post(root + '/assistant/turns', json={
            'id': tid, 'runtime': 'default', 'mode': 'ask', 'text': '规划一段短片',
        }))
        assert dup_events[-1]['error'] is not None
        after_dup = client.get(root + '/assistant').json()['tasks'][0]
        assert after_dup['stage'] == 'waiting_confirmation' and after_dup['planRevision'] == 1

        exec_events = frames(client.post(root + f'/assistant/tasks/{tid}/confirm-plan', json={'planRevision': 1}))
        assert exec_events[-1]['error'] is None
        assert exec_events[-1]['conversation']['tasks'][0]['stage'] == 'completed'


def test_restart_after_saving_continuation_plan_returns_original_result(fake_default_agent, monkeypatch):
    headers = session_headers()
    with TestClient(create_app(fake_default_agent), headers=headers) as client:
        pid, root = open_project(client, 'Saved before restart')
        task_id = uuid4()
        asked = ask_turn(client, root, 'Plan', turn_id=task_id)
        saved = submit_answer(client, root, asked['decisions'][0], 'duration', 'custom', customText='12 seconds')
    project_id = UUID(pid)
    cid = UUID(saved['continuationId'])
    projects = CreationProjects(fake_default_agent)
    store = DecisionStore(projects)
    store.claim_continuation(project_id, headers['X-OpenDirector-Session'], cid)
    store.mark_model_dispatched(project_id, task_id, cid)
    agent.Conversations(projects).update(
        project_id, headers['X-OpenDirector-Session'], conversation_id=UUID(asked['conversationId']),
        begin_segment={'turnId': str(cid), 'taskId': str(task_id), 'segmentKind': 'continuation'},
    )
    store.save_plan(project_id, cid, UpdatePlanInput(summary='12 seconds'))
    assert store.public_state(project_id, asked['conversationId'], cid)['decisions'][0]['status'] == 'resuming'

    async def unexpected_stream(*args):
        pytest.fail('The persisted plan must replay without starting the model')
        yield

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', unexpected_stream)
    with TestClient(create_app(LocalProjects(fake_default_agent.repository)), headers=headers) as client:
        current = client.get(root + '/assistant').json()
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

        # Releasing the browser session after the chain finishes must leave no leaked agent:<id> lease.
        assert client.delete(f'/api/creation/sessions/{session_id}').status_code == 200
        renamed = client.post(root + '/commands', json={
            'type': 'project.rename', 'projectId': pid, 'commandId': str(uuid4()),
            'expectedVersions': [{'objectType': 'project', 'id': pid, 'revision': 1}],
            'payload': {'name': 'Queue and lease renamed'},
        })
        assert renamed.status_code == 200 and renamed.json()['status'] == 'applied'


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

        def switch_after_real_claim(self, project_id, session, tid, payload, *, inspect_only=False):
            result = original_claim(self, project_id, session, tid, payload, inspect_only=inspect_only)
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


def test_confirm_plan_merges_updated_draft_models_and_falls_back_when_original_agent_removed(tmp_path, monkeypatch):
    local = LocalProjects(tmp_path)
    old_agent = dict(id=str(uuid4()), modelId='gpt-old', kind='agent', url='http://models.test/v1',
                     connectionType='api', protocol='openai', authMode='none', apiKey='')
    new_agent = dict(id=str(uuid4()), modelId='gpt-new', kind='agent', url='http://models.test/v1',
                     connectionType='api', protocol='openai', authMode='none', apiKey='')
    video_cfg = dict(id=str(uuid4()), modelId='seedance-test', kind='video', url='http://models.test/v1',
                     connectionType='api', protocol='volcengine', authMode='none', apiKey='')
    registry = {row['id']: row for row in (old_agent, new_agent, video_cfg)}

    def resolve_cfg(self, model_id, kind=None):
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
        seen_runs.append((run.config['id'] if run.config else None, dict(run.model_selections)))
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
        _, root = open_project(client, 'Draft Model Merge')
        tid = str(uuid4())
        conv = frames(client.post(root + '/assistant/turns', json={
            'id': tid, 'runtime': 'default', 'mode': 'ask', 'text': '规划视频',
            'modelId': old_agent['id'], 'modelSelections': {'agent': old_agent['id']},
        }))[-1]['conversation']
        task = conv['tasks'][0]

        # Delete the old agent config and select new_agent + video_cfg in conversation draft.
        registry.pop(old_agent['id'])
        assert client.put(root + '/assistant/draft', json={
            'conversationId': conv['conversationId'],
            'draft': '',
            'runtime': 'default',
            'modelSelections': {'agent': new_agent['id'], 'video': video_cfg['id']},
        }).status_code == 200

        done = frames(client.post(root + f'/assistant/tasks/{tid}/confirm-plan', json={'planRevision': task['planRevision']}))
        assert done[-1]['error'] is None
        assert done[-1]['conversation']['tasks'][0]['stage'] == 'completed'
        assert seen_runs[-1] == (new_agent['id'], {'agent': new_agent['id'], 'video': video_cfg['id']})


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
        assert 'not resent automatically' in rejected.json()['detail']
        assert read_decision(client, root, asked['decisions'][0]['requestId'])['status'] == 'status_unknown'


@pytest.mark.parametrize('segment', ['continuation', 'execution'])
def test_reads_during_launch_and_concurrent_replays_preserve_one_segment(configured_agent, monkeypatch, segment):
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
        if follow_count == 2:
            replay_attached.set()
        async for event in follow(self, *args, **kwargs):
            yield event

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    with TestClient(create_app(configured_agent), headers=session_headers()) as client:
        pid, root = open_project(client, 'Concurrent segment')
        asked = ask_turn(client, root, 'Plan')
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
        with ThreadPoolExecutor() as pool:
            first = pool.submit(client.post, url, json=body)
            try:
                assert launch_entered.wait(5)
                # Draft reads are intentionally unlocked so composer settings remain editable.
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
                assert replay_attached.wait(5)
                assert segment_runs == [segment_id]
                other_task = client.post(root + f'/assistant/tasks/{uuid4()}/confirm-plan', json={'planRevision': 1})
                assert other_task.status_code == 409 and other_task.json()['code'] == 'project_assistant_busy'
            finally:
                release_launch.set()
                release_runtime.set()
            first_events = frames(first.result(timeout=10))
            replay_events = frames(replay.result(timeout=10))
        assert first_events == replay_events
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
    ('en-US', 'Ask mode is available for Default, OpenCode, Claude Code, Codex, DeepSeek Harness, and Pi only.'),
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

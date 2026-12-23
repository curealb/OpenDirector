from test_creation_canvas_service import make_project_case
import asyncio
import json
import threading
from uuid import UUID, uuid4, uuid5

import httpx
import pytest
from fastapi.testclient import TestClient
from opendirector.agent.decisions import DecisionStore, UpdatePlanInput, step_operation_id
from opendirector.agent.model_gateway import ModelGateway
from opendirector.agent.tools import AgentTools
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.application.providers.model_availability import ModelAvailability
from opendirector.domain.creation.base import agent_command_id
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.generation import Job
from opendirector.domain.generation import GenerationError, GenerationFailure
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.capability_probe import CapabilityProbe
from opendirector_api import agent
from opendirector_api import agent as agent_api
from opendirector_api.agent import Conversations
from opendirector_api.main import create_app
from test_agent_decision_execution import claim_execution, save_duration_answer
from test_creation_canvas_service import media, project, send, ver  # noqa: F401  (project is a fixture)
from test_model_availability import NOW, document

pytestmark = pytest.mark.cpu


# Agent job lineage

# A job accepted for an Agent tool call keeps that call's identity in its own committed record.
#
# The Agent trace is a debugging artifact. These tests never read it: the originating turn, call
# and command are recovered from the project's committed state alone, including after a crash and
# a restart. Provider doubles only; nothing leaves the process.


@pytest.fixture
def anyio_backend():
    return 'asyncio'


class Provider:
    def __init__(self, mode='ok'):
        self.mode, self.calls, self.started = mode, [], asyncio.Event()
        self.release = asyncio.Event()

    def validate(self, kind, config):
        pass

    async def generate(self, config, task, submitted):
        self.calls.append(task['id'])
        self.started.set()
        if self.mode == 'hang':
            await self.release.wait()
        if self.mode == 'fail':
            raise ProjectError('provider exploded', 400)
        if self.mode == 'submit-not-sent':
            raise GenerationError(GenerationFailure(
                category='temporary', stage='submit', providerCode='submission_not_sent',
                message='rate limited', suggestion='retry later',
            ))
        return 'md', b'generated'


def stack(project, provider):
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = configs.save('agent', 'http://127.0.0.1:12345/v1', 'gen', '', connection_type='self_hosted',
                          protocol='openai', auth_mode='none')
    runner = CreationGeneration(store, configs, provider)
    return runner, AgentTools(store, runner, configs), config


async def submit(tools, project, config, turn, call, before=None):
    store, pid, session = project
    item, spec = media(project, 'text')
    changed = spec.model_copy(update={'prompt': call, 'modelConfigId': UUID(config['id'])})
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)], spec=changed).status == 'applied'
    snapshot = store.snapshot(pid)
    spec = next(s for s in snapshot.generationSpecs if s.id == spec.id)
    item = next(i for i in snapshot.canvasItems if i.id == item.id)
    arguments = dict(type='generation.submit',
                     payload=dict(specId=str(spec.id), expectedSpecRevision=spec.revision, originItemId=str(item.id)),
                     expectedVersions=json.loads(json.dumps([ver('generation_spec', spec), ver('canvas_item', item)], default=str)))
    if before:
        before()
    return await tools.execute(pid, turn, session, call, 'execute_command', arguments, [], None)


def stable_submission(project, config, prompt='cross-turn generation'):
    store, pid, session = project
    item, spec = media(project, 'text')
    changed = spec.model_copy(update={'prompt': prompt, 'modelConfigId': UUID(config['id'])})
    assert send(store, pid, 'generationSpec.update', session=session,
                versions=[ver('generation_spec', spec)], spec=changed).status == 'applied'
    snapshot = store.snapshot(pid)
    spec = next(s for s in snapshot.generationSpecs if s.id == spec.id)
    item = next(i for i in snapshot.canvasItems if i.id == item.id)
    return dict(type='generation.submit',
                payload=dict(specId=str(spec.id), expectedSpecRevision=spec.revision, originItemId=str(item.id)),
                expectedVersions=json.loads(json.dumps([
                    ver('generation_spec', spec), ver('canvas_item', item)], default=str)))


def lineage_client(store):
    # The real application, so ProjectError and the other handlers apply. No `with`: lifespan (job recovery) never starts.
    return TestClient(create_app(store.local), headers={'X-OpenDirector-Request': '1'})


def jobs_url(pid, turn):
    return f'/api/creation/projects/{pid}/assistant/turns/{turn}/jobs'


def turn_jobs(client, pid, turn):
    response = client.get(jobs_url(pid, turn))
    assert response.status_code == 200, response.text
    return response.json()


def commit_files(store):
    return sorted((f.name, f.stat().st_mtime_ns) for f in store.local.root.rglob('commits/*.json'))


async def settled(runner):
    await asyncio.gather(*(job.future for job in list(runner.jobs.values())))


@pytest.mark.anyio
@pytest.mark.parametrize('followup', [None, 'answer_saved', 'status_unknown'])
async def test_plan_recovery_follows_accepted_job_until_it_succeeds(project, agent_plan, followup):
    store, pid, session = project
    provider = Provider('hang')
    runner, tools, config = stack(project, provider)
    decisions = tools.decisions
    plan = agent_plan(decisions, 'Generate a result')
    task_id = UUID(plan['taskId'])
    turn = claim_execution(decisions, pid, task_id, session)
    call = f"cli:{step_operation_id(plan, plan['plan']['steps'][0])}"
    try:
        receipt = await submit(tools, project, config, turn, call)
        assert receipt['status'] == 'accepted'
        await asyncio.wait_for(provider.started.wait(), 5)
        if followup:
            resume = save_duration_answer(decisions, pid, turn, session)
            if followup == 'status_unknown':
                decisions.claim_continuation(pid, session, resume)
                decisions.mark_model_dispatched(pid, task_id, resume)
                decisions.finalize_segment(pid, resume, reply_text='', segment_status='stopped')
            waiting = decisions.public_state(pid, plan['conversationId'])['tasks'][0]
        else:
            waiting = decisions.finalize_segment(pid, turn, reply_text='Submitted.', segment_status='complete')
        assert waiting['stage'] == (followup or 'waiting_jobs')
        assert waiting['plan']['steps'][0]['status'] == 'in_progress'
        provider.release.set()
        await settled(runner)
        restored = CreationProjects(LocalProjects(store.local.repository))
        done = DecisionStore(restored).public_state(pid, plan['conversationId'])['tasks'][0]
        assert done['stage'] == (followup or 'completed')
        assert done['plan']['steps'][0]['status'] == 'completed'
        assert len(provider.calls) == 1 and restored.snapshot(pid).jobs[0].asset is not None
    finally:
        provider.release.set()
        await runner.close()


@pytest.mark.anyio
async def test_auto_job_progress_is_independent_of_turn_lifetime(tmp_path_factory):
    for ending, outcome, expected in [
        ('active', 'ok', 'completed'), ('finish_first', 'ok', 'completed'), ('complete', 'fail', 'failed'),
        ('complete', 'interrupted', 'pending'), ('stopped', 'ok', 'completed'),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        await check_auto_job_progress_is_independent_of_turn_lifetime(project, ending, outcome, expected)


async def check_auto_job_progress_is_independent_of_turn_lifetime(project, ending, outcome, expected):
    store, pid, session = project
    provider = Provider('hang')
    runner, tools, config = stack(project, provider)
    turn, conversation = uuid4(), uuid5(pid, 'assistant')
    decisions = tools.decisions
    decisions.begin_task(pid, conversation, turn, mode='auto', runtime='codex', referenced_asset_ids=[])
    plan = decisions.save_plan(pid, turn, UpdatePlanInput(summary='Generate', steps=['Generate text', 'Other']))['task']
    call = f"cli:{step_operation_id(plan, plan['plan']['steps'][0])}"
    try:
        receipt = await submit(tools, project, config, turn, call)
        assert receipt['status'] == 'accepted'
        await asyncio.wait_for(provider.started.wait(), 5)
        if ending in {'complete', 'stopped'}:
            decisions.finalize_segment(pid, turn, reply_text='', segment_status=ending)
        if outcome == 'interrupted':
            await runner.close()
        else:
            provider.mode = outcome
            provider.release.set()
            await settled(runner)
        if ending == 'finish_first':
            finished = decisions.finalize_segment(pid, turn, reply_text='', segment_status='complete')
            assert finished['plan']['steps'][0]['status'] == 'completed'
        restored = CreationProjects(LocalProjects(store.local.repository))
        reopened = DecisionStore(restored)
        active = turn if ending == 'active' else None
        current = reopened.public_state(pid, conversation, active)['tasks'][0]
        assert [step['status'] for step in current['plan']['steps']] == [expected, 'pending']
        assert current['stage'] == {'active': 'running', 'stopped': 'interrupted'}.get(ending, 'completed')
        if active:
            decisions.require_write_authorization(pid, turn)
            current = decisions.finalize_segment(pid, turn, reply_text='', segment_status='complete')
            assert current['stage'] == 'completed'
        with pytest.raises(ProjectError):
            decisions.require_write_authorization(pid, turn)
        assert reopened.public_state(pid, conversation)['tasks'] == [current]
        assert len(provider.calls) == len(restored.snapshot(pid).jobs) == 1
    finally:
        provider.release.set()
        await runner.close()


@pytest.mark.anyio
async def test_auto_recovers_committed_write_on_first_read_after_lost_receipt(tmp_path_factory):
    for kind in ['generation.submit', 'asset.writeText']:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            project = make_project_case(tmp_path)
            await check_auto_recovers_committed_write_on_first_read_after_lost_receipt(project, monkeypatch, kind)


async def check_auto_recovers_committed_write_on_first_read_after_lost_receipt(project, monkeypatch, kind):
    store, pid, session = project
    provider = Provider()
    runner, tools, config = stack(project, provider)
    turn, conversation = uuid4(), uuid5(pid, 'assistant')
    decisions = tools.decisions
    decisions.begin_task(pid, conversation, turn, mode='auto', runtime='codex', referenced_asset_ids=[])
    plan = decisions.save_plan(pid, turn, UpdatePlanInput(summary='Write', steps=['Write text']))['task']
    call = f"cli:{step_operation_id(plan, plan['plan']['steps'][0])}"

    def lose_receipt(*args):
        raise OSError('lost receipt')

    try:
        monkeypatch.setattr(decisions, 'record_accepted_receipt', lose_receipt)
        with pytest.raises(OSError, match='lost receipt'):
            if kind == 'generation.submit':
                await submit(tools, project, config, turn, call)
            else:
                await tools.execute(pid, turn, session, call, 'execute_command', {
                    'type': kind, 'payload': {'name': 'notes.md', 'text': 'Recovered'},
                }, [], None, 'codex')
        await settled(runner)
        decisions.finalize_segment(pid, turn, reply_text='', segment_status='stopped')
        restored = CreationProjects(LocalProjects(store.local.repository))
        reopened = DecisionStore(restored)
        current = reopened.public_state(pid, conversation)['tasks'][0]
        assert current['stage'] == 'interrupted' and not current['pendingWrites']
        assert current['plan']['steps'][0]['status'] == 'completed'
        receipt, = current['acceptedReceipts']
        assert receipt['receipt'] == restored.receipt(pid, UUID(call.removeprefix('cli:'))).model_dump(mode='json')
        assert reopened.public_state(pid, conversation)['tasks'] == [current]
        assert len(provider.calls) == len(restored.snapshot(pid).jobs) == (1 if kind == 'generation.submit' else 0)
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_agent_job_origin_matches_the_committed_receipt(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_agent_job_origin_matches_the_committed_receipt(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_cli_generation_submit_replays_across_turns_without_another_job_or_provider_call(project)


async def check_agent_job_origin_matches_the_committed_receipt(project):
    store, pid, session = project
    provider = Provider()
    runner, tools, config = stack(project, provider)
    turn, call = uuid4(), 'cli:' + str(uuid4())
    receipt = await submit(tools, project, config, turn, call)
    await settled(runner)
    await runner.close()
    assert receipt['status'] == 'accepted'
    command_id = UUID(call.removeprefix('cli:'))
    assert UUID(receipt['commandId']) == command_id
    job = store.snapshot(pid).jobs[0]
    # Job -> Turn: stored on the job itself.
    assert (job.agentRunId, job.agentCallId) == (turn, call)
    # Turn -> Job and the derived identities agree with the committed receipt.
    assert receipt['jobIds'] == [str(job.id)] == [str(j) for j in store.receipt(pid, command_id).jobIds]
    assert job.id == uuid5(command_id, 'job')
    assert job.status == 'succeeded'


async def check_cli_generation_submit_replays_across_turns_without_another_job_or_provider_call(project):
    store, pid, session = project
    provider = Provider()
    runner, tools, config = stack(project, provider)
    arguments = stable_submission(project, config)
    operation_id = uuid4()
    call = f'cli:{operation_id}'
    first = await tools.execute(pid, uuid4(), session, call, 'execute_command', arguments, [], None)
    await settled(runner)
    assert first['status'] == 'accepted' and first['commandId'] == str(operation_id)
    replay = await tools.execute(pid, uuid4(), session, call, 'execute_command', arguments, [], None)
    await settled(runner)
    await runner.close()
    assert replay == first
    assert len(store.snapshot(pid).jobs) == 1
    assert len(provider.calls) == 1


@pytest.mark.anyio
async def test_cli_generation_submit_replay_leaves_failed_jobs_unchanged(tmp_path_factory):
    for mode, recovery, resume_allowed in [
        ('fail', 'review', False),
        ('submit-not-sent', 'submit', True),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        await check_cli_generation_submit_replay_leaves_failed_jobs_unchanged(project, mode, recovery, resume_allowed)


async def check_cli_generation_submit_replay_leaves_failed_jobs_unchanged(
    project, mode, recovery, resume_allowed,
):
    store, pid, session = project
    provider = Provider(mode)
    runner, tools, config = stack(project, provider)
    arguments = stable_submission(project, config)
    operation_id = uuid4()
    call = f'cli:{operation_id}'
    first = await tools.execute(pid, uuid4(), session, call, 'execute_command', arguments, [], None)
    await settled(runner)
    [job] = store.snapshot(pid).jobs
    assert (job.status, job.recovery, job.resumeAllowed) == ('failed', recovery, resume_allowed)
    assert len(provider.calls) == 1
    before_job = job.model_dump(mode='json')
    before_files = commit_files(store)

    replay = await tools.execute(pid, uuid4(), session, call, 'execute_command', arguments, [], None)
    await settled(runner)
    await runner.close()
    assert replay == first
    [after] = store.snapshot(pid).jobs
    assert after.model_dump(mode='json') == before_job
    assert len(provider.calls) == 1
    assert commit_files(store) == before_files


@pytest.mark.anyio
async def test_concurrent_cli_generation_submit_keeps_one_failed_job(tmp_path_factory):
    for mode, recovery, resume_allowed in [
        ('fail', 'review', False),
        ('submit-not-sent', 'submit', True),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        await check_concurrent_cli_generation_submit_keeps_one_failed_job(project, mode, recovery, resume_allowed)


async def check_concurrent_cli_generation_submit_keeps_one_failed_job(
    project, mode, recovery, resume_allowed,
):
    store, pid, session = project
    provider = Provider(mode)
    runner, tools, config = stack(project, provider)
    arguments = stable_submission(project, config)
    operation_id = uuid4()
    call = f'cli:{operation_id}'
    commands = [parse_command({**arguments, 'projectId': pid, 'commandId': str(operation_id)}) for _ in range(2)]
    first, second = await asyncio.gather(*(
        runner.execute(command, session=session, source='agent', agent_origin=(uuid4(), call))
        for command in commands
    ))
    await settled(runner)
    assert first == second
    [job] = store.snapshot(pid).jobs
    assert (job.status, job.recovery, job.resumeAllowed) == ('failed', recovery, resume_allowed)
    assert len(provider.calls) == 1
    before_job = job.model_dump(mode='json')
    before_files = commit_files(store)
    replay = await runner.execute(commands[0], session=session, source='agent', agent_origin=(uuid4(), call))
    await settled(runner)
    await runner.close()
    assert replay == first
    [after] = store.snapshot(pid).jobs
    assert after.model_dump(mode='json') == before_job
    assert len(provider.calls) == 1
    assert commit_files(store) == before_files


@pytest.mark.anyio
async def test_concurrent_cli_generation_submit_different_input_conflicts(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_concurrent_cli_generation_submit_different_input_conflicts(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_concurrent_cli_generation_submit_replay_returns_the_same_receipt(project)


async def check_concurrent_cli_generation_submit_different_input_conflicts(project):
    store, pid, session = project
    validated, release = threading.Event(), threading.Event()

    class BlockingProvider(Provider):
        def validate(self, kind, config):
            validated.set()
            if not release.wait(5):
                raise TimeoutError('validation release timed out')

    provider = BlockingProvider()
    runner, tools, config = stack(project, provider)
    arguments = stable_submission(project, config, prompt='concurrent conflict')
    operation_id = uuid4()
    call = f'cli:{operation_id}'
    first_arguments = {**arguments, 'payload': {**arguments['payload'], 'adoptionPolicy': 'if_current'}}
    second_arguments = {**arguments, 'payload': {**arguments['payload'], 'adoptionPolicy': 'candidate_only'}}
    first_command = parse_command({**first_arguments, 'projectId': pid, 'commandId': str(operation_id)})
    second_command = parse_command({**second_arguments, 'projectId': pid, 'commandId': str(operation_id)})
    first_task = asyncio.create_task(
        runner.execute(first_command, session=session, source='agent', agent_origin=(uuid4(), call)))
    try:
        assert await asyncio.to_thread(validated.wait, 5)
        with pytest.raises(ProjectError) as conflict:
            await runner.execute(second_command, session=session, source='agent', agent_origin=(uuid4(), call))
        assert (conflict.value.status, conflict.value.code) == (409, 'command_conflict')
    finally:
        release.set()
    first = await first_task
    await settled(runner)
    await runner.close()
    assert first.status == 'accepted' and first.commandId == operation_id
    [job] = store.snapshot(pid).jobs
    assert job.adoptionPolicy == 'if_current'
    assert len(provider.calls) == 1


async def check_concurrent_cli_generation_submit_replay_returns_the_same_receipt(project):
    store, pid, session = project
    provider = Provider()
    runner, tools, config = stack(project, provider)
    arguments = stable_submission(project, config, prompt='concurrent success')
    operation_id = uuid4()
    call = f'cli:{operation_id}'
    commands = [parse_command({**arguments, 'projectId': pid, 'commandId': str(operation_id)}) for _ in range(2)]
    first, second = await asyncio.gather(*(
        runner.execute(command, session=session, source='agent', agent_origin=(uuid4(), call))
        for command in commands
    ))
    await settled(runner)
    replay_first, replay_second = await asyncio.gather(*(
        runner.execute(command, session=session, source='agent', agent_origin=(uuid4(), call))
        for command in commands
    ))
    await settled(runner)
    await runner.close()
    assert first == second == replay_first == replay_second
    assert first.status == 'accepted' and len(store.snapshot(pid).jobs) == 1
    assert len(provider.calls) == 1


@pytest.mark.anyio
async def test_prepare_then_execute_starts_a_queued_job_once(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_prepare_then_execute_starts_a_queued_job_once(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_upgraded_legacy_cli_job_reports_its_turn_scoped_command_id(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_one_turn_records_every_job_it_accepted_and_nothing_else(project)


async def check_prepare_then_execute_starts_a_queued_job_once(project):
    store, pid, session = project
    provider = Provider()
    runner, tools, config = stack(project, provider)
    arguments = stable_submission(project, config, prompt='prepared job')
    operation_id = uuid4()
    call = f'cli:{operation_id}'
    command = parse_command({**arguments, 'projectId': pid, 'commandId': str(operation_id)})
    prepared = runner.prepare(command, session=session, source='agent', agent_origin=(uuid4(), call))
    assert prepared.status == 'accepted'
    [queued] = store.snapshot(pid).jobs
    assert queued.status == 'queued'
    assert not provider.calls
    replayed = await runner.execute(command, session=session, source='agent', agent_origin=(uuid4(), call))
    await settled(runner)
    await runner.close()
    assert replayed == prepared
    [job] = store.snapshot(pid).jobs
    assert job.status == 'succeeded'
    assert len(provider.calls) == 1


async def check_upgraded_legacy_cli_job_reports_its_turn_scoped_command_id(project):
    store, pid, session = project
    runner, tools, config = stack(project, Provider())
    arguments = stable_submission(project, config, prompt='legacy job')
    turn, operation_id = uuid4(), uuid4()
    call = f'cli:{operation_id}'
    legacy_command_id = agent_command_id(turn, call)
    command = parse_command({**arguments, 'projectId': pid, 'commandId': str(legacy_command_id)})
    receipt = await runner.execute(command, session=session, source='agent', agent_origin=(turn, call))
    await settled(runner)
    await runner.close()
    assert receipt.status == 'accepted' and receipt.commandId == legacy_command_id
    client = lineage_client(store)
    [row] = turn_jobs(client, pid, turn)
    assert (row['commandId'], row['callId'], row['jobId']) == (
        str(legacy_command_id), call, str(receipt.jobIds[0]),
    )
    assert store.receipt(pid, legacy_command_id).jobIds == receipt.jobIds
    with pytest.raises(ProjectError) as missing:
        store.receipt(pid, operation_id)
    assert missing.value.code == 'missing_receipt'
    messages = [
        {'id': str(turn), 'role': 'user', 'text': 'legacy'},
        {'id': str(uuid5(turn, 'assistant')), 'role': 'assistant', 'status': 'stopped',
         'tools': [{'id': call, 'name': 'opendirector generation submit', 'status': 'complete'}]},
    ]
    [inherited] = agent_api.inherited_jobs(messages, str(turn), store.snapshot(pid).jobs)
    assert inherited['commandId'] == str(legacy_command_id)


@pytest.mark.anyio
async def test_background_failure_is_reported_as_failure_with_the_original_identity(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_background_failure_is_reported_as_failure_with_the_original_identity(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_turn_jobs_route_resolves_job_receipt_and_failure_without_the_trace(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_job_is_still_traced_after_the_agent_trace_file_is_deleted(project)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        await check_turn_jobs_route_order_does_not_depend_on_stored_order(project, monkeypatch)


async def check_background_failure_is_reported_as_failure_with_the_original_identity(project):
    store, pid, session = project
    runner, tools, config = stack(project, Provider('fail'))
    turn = uuid4()
    receipt = await submit(tools, project, config, turn, 'call-1')
    await settled(runner)
    await runner.close()
    assert receipt['status'] == 'accepted'            # the tool call succeeded; the job did not
    [job] = store.snapshot(pid).jobs
    assert str(job.id) == receipt['jobIds'][0] and job.status == 'failed'
    assert (job.agentRunId, job.agentCallId) == (turn, 'call-1')
    assert job.errorDetails.message == 'provider exploded' and job.asset is None
    assert (job.recovery, job.resumeAllowed) == ('review', False)


async def check_one_turn_records_every_job_it_accepted_and_nothing_else(project):
    store, pid, session = project
    runner, tools, config = stack(project, Provider())
    turn, other = uuid4(), uuid4()
    first = await submit(tools, project, config, turn, 'call-a')
    second = await submit(tools, project, config, turn, 'call-b')
    await submit(tools, project, config, other, 'call-a')      # same call id, different turn
    item, spec = media(project, 'text')                        # a job nobody's Agent submitted
    spec = spec.model_copy(update={'prompt': 'ui', 'modelConfigId': UUID(config['id'])})
    current = store.snapshot(pid)
    base = next(s for s in current.generationSpecs if s.id == spec.id)
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', base)], spec=spec).status == 'applied'
    current = store.snapshot(pid)
    spec, item = next(s for s in current.generationSpecs if s.id == spec.id), next(i for i in current.canvasItems if i.id == item.id)
    ui = await runner.execute(parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('generation_spec', spec), ver('canvas_item', item)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=item.id))), session=session)
    await settled(runner)
    await runner.close()
    jobs = store.snapshot(pid).jobs
    mine = [j for j in jobs if j.agentRunId == turn]
    assert sorted(str(j.id) for j in mine) == sorted([first['jobIds'][0], second['jobIds'][0]])
    assert {j.agentCallId for j in mine} == {'call-a', 'call-b'}
    assert sorted(j.agentCallId for j in jobs if j.agentRunId == other) == ['call-a']
    ui_job = next(j for j in store.snapshot(pid).jobs if str(j.id) == str(ui.jobIds[0]))
    assert ui_job.agentRunId is None and ui_job.status == 'succeeded'
    assert 'agentRunId' not in ui_job.model_dump(mode='json') and 'agentCallId' not in ui_job.model_dump(mode='json')


@pytest.mark.anyio
async def test_origin_survives_a_crash_after_the_commit_intent_is_durable(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_origin_survives_a_crash_after_the_commit_intent_is_durable(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_interrupted_job_keeps_origin_and_a_restart_does_not_resubmit_it(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_origin_is_recorded_whole_or_not_at_all_and_old_records_still_validate(project)


async def check_origin_survives_a_crash_after_the_commit_intent_is_durable(project):
    store, pid, session = project
    runner, tools, config = stack(project, Provider())
    def crash(stage):
        if stage == 'journaled':
            raise RuntimeError('process died')
    def arm():                       # only the submit commit is interrupted, not the fixture setup
        store._checkpoint = crash
    turn = uuid4()
    with pytest.raises(RuntimeError):
        await submit(tools, project, config, turn, 'call-1', before=arm)
    await runner.close()
    # New process: opening the project rolls the journaled commit forward.
    reopened = CreationProjects(LocalProjects(store.local.repository))
    provider = Provider()
    restarted = CreationGeneration(reopened, ModelConfigs(store.local.repository), provider)
    [job] = reopened.snapshot(pid).jobs
    assert (job.status, job.agentRunId, job.agentCallId) == ('queued', turn, 'call-1')
    assert reopened.receipt(pid, agent_command_id(turn, 'call-1')).jobIds == (job.id,)
    await restarted.start()
    await settled(restarted)
    await restarted.close()
    assert len(provider.calls) == 1
    assert reopened.snapshot(pid).jobs[0].status == 'succeeded'


async def check_interrupted_job_keeps_origin_and_a_restart_does_not_resubmit_it(project):
    store, pid, session = project
    provider = Provider('hang')
    runner, tools, config = stack(project, provider)
    turn = uuid4()
    await submit(tools, project, config, turn, 'call-1')
    await asyncio.wait_for(provider.started.wait(), 3)
    await runner.close()                                        # the service stops while the provider call is open
    reopened = CreationProjects(LocalProjects(store.local.repository))
    after = Provider()
    restarted = CreationGeneration(reopened, ModelConfigs(store.local.repository), after)
    await restarted.start()
    await restarted.close()
    [job] = reopened.snapshot(pid).jobs
    assert (job.status, job.agentRunId, job.agentCallId) == ('interrupted', turn, 'call-1')
    assert job.recovery == 'review' and not job.resumeAllowed
    assert after.calls == []                                     # no second paid submission


async def check_origin_is_recorded_whole_or_not_at_all_and_old_records_still_validate(project):
    store, pid, session = project
    runner, tools, config = stack(project, Provider())
    await submit(tools, project, config, uuid4(), 'call-1')
    await settled(runner)
    await runner.close()
    recorded = store.snapshot(pid).jobs[0].model_dump(mode='json')
    half = {key: value for key, value in recorded.items() if key != 'agentCallId'}
    with pytest.raises(ValueError):
        Job.model_validate(half)
    legacy = {key: value for key, value in recorded.items() if key not in {'agentRunId', 'agentCallId'}}
    assert Job.model_validate(legacy).agentRunId is None          # a record written before this field existed
    assert 'agentRunId' not in Job.model_validate(legacy).model_dump(mode='json')


def test_origin_can_only_be_written_by_submit_never_by_an_agent_checkpoint():
    from opendirector.agent.tools import COMMANDS
    assert 'job.checkpoint' not in COMMANDS and 'generation.submit' in COMMANDS


async def check_turn_jobs_route_resolves_job_receipt_and_failure_without_the_trace(project):
    store, pid, session = project
    runner, tools, config = stack(project, Provider())
    turn, call = uuid4(), 'cli:' + str(uuid4())
    receipt = await submit(tools, project, config, turn, call)
    await settled(runner)
    await runner.close()
    failing, failing_tools, failing_config = stack(project, Provider('fail'))
    failed_turn = uuid4()
    failed_receipt = await submit(failing_tools, project, failing_config, failed_turn, 'call-1')
    await settled(failing)
    await failing.close()
    client = lineage_client(store)
    [row] = turn_jobs(client, pid, turn)
    assert (row['jobId'], row['commandId'], row['callId'], row['status']) == (receipt['jobIds'][0], receipt['commandId'], call, 'succeeded')
    assert row['asset']['assetId'] and row['errorDetails'] is None
    assert turn_jobs(client, pid, uuid4()) == []
    [bad] = turn_jobs(client, pid, failed_turn)
    assert bad['jobId'] == failed_receipt['jobIds'][0] and bad['status'] == 'failed'
    assert bad['errorDetails']['message'] == 'provider exploded' and bad['asset'] is None
    assert (bad['recovery'], bad['resumeAllowed']) == ('review', False)


async def check_job_is_still_traced_after_the_agent_trace_file_is_deleted(project):
    store, pid, session = project
    runner, tools, config = stack(project, Provider())
    turn = uuid4()
    receipt = await submit(tools, project, config, turn, 'call-1')
    await settled(runner)
    await runner.close()
    trace = Conversations(store).path(pid) / 'agent-runs' / f'{turn}.opencode.jsonl'
    trace.parent.mkdir(parents=True, exist_ok=True)
    trace.write_text('{"debug": "tool call"}\n', encoding='utf-8')
    client = lineage_client(store)
    assert client.get(f'/api/creation/projects/{pid}/assistant/traces/{turn}/opencode').status_code == 200
    trace.unlink()
    assert client.get(f'/api/creation/projects/{pid}/assistant/traces/{turn}/opencode').status_code == 404
    [row] = turn_jobs(client, pid, turn)
    assert (row['jobId'], row['callId'], row['commandId']) == (receipt['jobIds'][0], 'call-1', receipt['commandId'])
    job = store.snapshot(pid).jobs[0]
    assert (job.agentRunId, job.agentCallId) == (turn, 'call-1')
    assert store.receipt(pid, agent_command_id(turn, 'call-1')).jobIds == (job.id,)


async def check_turn_jobs_route_order_does_not_depend_on_stored_order(project, monkeypatch):
    store, pid, session = project
    runner, tools, config = stack(project, Provider())
    turn = uuid4()
    for call in ('call-a', 'call-b', 'call-c'):
        await submit(tools, project, config, turn, call)
    await settled(runner)
    await runner.close()
    client = lineage_client(store)
    expected = [row['callId'] for row in turn_jobs(client, pid, turn)]
    assert expected == ['call-a', 'call-b', 'call-c']      # creation order
    original = CreationProjects.snapshot
    monkeypatch.setattr(CreationProjects, 'snapshot',
                        lambda self, project_id: (lambda s: s.model_copy(update={'jobs': tuple(reversed(s.jobs))}))(original(self, project_id)))
    assert [row['callId'] for row in turn_jobs(client, pid, turn)] == expected


def test_turn_jobs_route_uses_the_application_error_for_an_unknown_project(project):
    store, pid, session = project
    response = lineage_client(store).get(jobs_url(uuid4(), uuid4()))
    assert response.status_code == 404
    assert response.json()['code']


@pytest.mark.anyio
async def test_lineage_reads_never_write_or_start_work(project):
    store, pid, session = project
    provider = Provider()
    runner, tools, config = stack(project, provider)
    turn = uuid4()
    await submit(tools, project, config, turn, 'call-1')
    await settled(runner)
    await runner.close()
    client = lineage_client(store)
    before, calls, cursor = commit_files(store), len(provider.calls), store.snapshot(pid).eventCursor
    for _ in range(3):
        turn_jobs(client, pid, turn)
        store.receipt(pid, agent_command_id(turn, 'call-1'))
    assert (commit_files(store), len(provider.calls), store.snapshot(pid).eventCursor) == (before, calls, cursor)
    assert runner.jobs == {}


# Assistant capability parameters

# Assistant admission checks the parameters forwarded by the real model gateway.


@pytest.mark.parametrize('locale', ['en-US', 'zh-CN'])
@pytest.mark.parametrize('scenario', [
    'limited', 'boundary', 'above', 'expired', 'unknown', 'unknown_with_limit', 'missing', 'failed',
    'changed', 'narrowed', 'native',
])
def test_assistant_parameters_at_admission_and_gateway(tmp_path, monkeypatch, locale, scenario):
    configs = ModelConfigs(tmp_path)
    saved = configs.save('agent', 'http://assistant.test/v1', 'demo', '',
                         connection_type='self_hosted', auth_mode='none')
    queries, checked, posts, turns = [], [], [], []
    state = {'maximum': 8192 if scenario in {'boundary', 'changed', 'narrowed'} else
             8193 if scenario == 'above' else 1024}

    def discover(request):
        queries.append(request)
        value = document(now=NOW - (30 if scenario == 'expired' else 0),
                         support='unknown' if scenario.startswith('unknown') else 'supported')
        route = value['models'][0]['operations']['chat']['profiles'][0]['routes'][0]
        route['request'] = {'parameters': {'max_tokens': {'type': 'integer', 'maximum': state['maximum']}}}
        if scenario == 'unknown':
            del route['request']
        return httpx.Response(404 if scenario == 'missing' else 503 if scenario == 'failed' else 200, json=value)

    probe = CapabilityProbe(transport=httpx.MockTransport(discover), clock=lambda: NOW, wall_clock=lambda: NOW)
    original = ModelAvailability.require

    def require(self, config, request, prepared=None):
        checked.append(dict(request.parameters))
        return original(self, config, request, prepared)

    def respond(request):
        assert request.method == 'POST' and request.url.path == '/v1/chat/completions'
        posts.append(json.loads(request.content))
        return httpx.Response(200, json={'text': 'Fixture response'})

    async def stream(self, context):
        turns.append(context)
        if context.config is None:
            yield {'type': 'delta', 'text': 'Native fixture response'}
            return
        gateway = ModelGateway(context.config, context.thinking, 'fixture-token',
                               str(context.project_id), str(context.turn_id), httpx.MockTransport(respond))
        server = await asyncio.start_server(gateway.connect, '127.0.0.1', 0)
        try:
            port = server.sockets[0].getsockname()[1]
            async with httpx.AsyncClient(trust_env=False) as client:
                response = await client.post(f'http://127.0.0.1:{port}/chat/completions',
                    headers={'Authorization': 'Bearer fixture-token'},
                    json={'messages': context.messages, 'max_tokens': 1})
                response.raise_for_status()
                yield {'type': 'delta', 'text': response.json()['text']}
        finally:
            server.close()
            await server.wait_closed()
            await asyncio.gather(*list(gateway.active))

    async def skills(*args):
        if scenario == 'changed':
            configs.save('agent', 'http://changed.test/v1', 'demo', '', saved['id'], connection_type='self_hosted')
        elif scenario == 'narrowed':
            state['maximum'] = 1024
            await asyncio.to_thread(probe.query, configs.resolve(saved['id'], 'agent'), manual=True)
        return []

    monkeypatch.setattr(ModelAvailability, 'require', require)
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', skills)
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4()), 'Accept-Language': locale}
    with TestClient(create_app(LocalProjects(tmp_path), capability_probe=probe), headers=headers) as client:
        pid = str(uuid4())
        base = f'/api/creation/projects/{pid}'
        client.post(base + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': 'Assistant parameter review'}}).raise_for_status()
        client.post(base + '/open').raise_for_status()
        response = client.post(base + '/assistant/turns', json={'id': str(uuid4()), 'text': 'Keep this prompt',
            'modelId': saved['id'], 'runtime': 'codex' if scenario == 'native' else 'default'})
        messages = client.get(base + '/assistant').json()['messages']
        parameter_error = ('The selected parameter does not meet the service requirements.'
                           if locale == 'en-US' else '所选参数不符合服务要求。')
        if scenario in {'limited', 'unknown_with_limit', 'changed', 'narrowed'}:
            assert not turns and not posts and not messages
            if scenario in {'limited', 'unknown_with_limit'}:
                assert response.status_code == 409 and response.json()['detail'] == parameter_error
            else:
                assert response.status_code == 200
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                assert not any(item['type'] == 'start' for item in events)
                assert events[-1]['type'] == 'end' and events[-1]['error']
                if scenario == 'narrowed':
                    assert parameter_error in json.dumps(events[-1]['error'], ensure_ascii=False)
        else:
            assert response.status_code == 200 and len(turns) == 1
            assert messages[0]['text'] == 'Keep this prompt'
            assert messages[-1]['status'] == 'complete'
            if scenario != 'native':
                assert len(posts) == 1 and posts[0]['max_tokens'] == 8192
        if scenario == 'native':
            assert not queries and not checked and not posts
        else:
            assert checked == [{'max_tokens': 8192}] * (1 if scenario in {'limited', 'unknown_with_limit'} else 2)


def test_assistant_admission_matches_extended_gateway_ceiling(tmp_path, monkeypatch):
    configs = ModelConfigs(tmp_path)
    saved = configs.save(
        'agent', 'https://api.deepseek.com/v1', 'deepseek-reasoner', 'sk-ds',
        connection_type='self_hosted',
    )
    checked, posts = [], []
    state = {'maximum': 65536, 'narrow_on_skills': False}

    def discover(_request):
        value = document(model='deepseek-reasoner', now=NOW, support='supported')
        route = value['models'][0]['operations']['chat']['profiles'][0]['routes'][0]
        route['request'] = {'parameters': {'max_tokens': {'type': 'integer', 'maximum': state['maximum']}}}
        return httpx.Response(200, json=value)

    probe = CapabilityProbe(transport=httpx.MockTransport(discover), clock=lambda: NOW, wall_clock=lambda: NOW)
    original = ModelAvailability.require

    def require(self, config, request, prepared=None):
        checked.append(dict(request.parameters))
        return original(self, config, request, prepared)

    def respond(request):
        posts.append(json.loads(request.content))
        return httpx.Response(200, json={'text': 'ok'})

    async def stream(self, context):
        gateway = ModelGateway(context.config, context.thinking, 'fixture-token',
                               str(context.project_id), str(context.turn_id), httpx.MockTransport(respond))
        server = await asyncio.start_server(gateway.connect, '127.0.0.1', 0)
        try:
            port = server.sockets[0].getsockname()[1]
            async with httpx.AsyncClient(trust_env=False) as client:
                response = await client.post(f'http://127.0.0.1:{port}/chat/completions',
                    headers={'Authorization': 'Bearer fixture-token'},
                    json={'messages': context.messages, 'max_tokens': 1})
                response.raise_for_status()
                yield {'type': 'delta', 'text': response.json()['text']}
        finally:
            server.close()
            await server.wait_closed()
            await asyncio.gather(*list(gateway.active))

    async def skills(*args):
        if state['narrow_on_skills']:
            state['maximum'] = 65536
            await asyncio.to_thread(probe.query, configs.resolve(saved['id'], 'agent'), manual=True)
        return []

    monkeypatch.setattr(ModelAvailability, 'require', require)
    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', skills)
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4()), 'Accept-Language': 'en-US'}
    with TestClient(create_app(LocalProjects(tmp_path), capability_probe=probe), headers=headers) as client:
        pid = str(uuid4())
        base = f'/api/creation/projects/{pid}'
        client.post(base + '/commands', json={'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': 'DeepSeek ceiling check'}}).raise_for_status()
        client.post(base + '/open').raise_for_status()

        denied_high = client.post(base + '/assistant/turns', json={
            'id': str(uuid4()), 'text': 'High exceeds 65536', 'modelId': saved['id'], 'runtime': 'default', 'thinking': 'high',
        })
        assert denied_high.status_code == 409
        assert not posts
        assert client.get(base + '/assistant').json()['messages'] == []
        assert checked == [{'max_tokens': 131072}]

        allowed_low = client.post(base + '/assistant/turns', json={
            'id': str(uuid4()), 'text': 'Low fits 65536', 'modelId': saved['id'], 'runtime': 'default', 'thinking': 'low',
        })
        assert allowed_low.status_code == 200
        assert len(posts) == 1 and posts[0]['max_tokens'] == 65536
        assert checked[-2:] == [{'max_tokens': 65536}, {'max_tokens': 65536}]

        state['maximum'] = 131072
        state['narrow_on_skills'] = True
        probe.query(configs.resolve(saved['id'], 'agent'), manual=True)
        narrowed_high = client.post(base + '/assistant/turns', json={
            'id': str(uuid4()), 'text': 'Narrowed before revalidate', 'modelId': saved['id'], 'runtime': 'default', 'thinking': 'high',
        })
        assert narrowed_high.status_code == 200
        events = [json.loads(line[6:]) for line in narrowed_high.text.splitlines() if line.startswith('data: ')]
        assert not any(item['type'] == 'start' for item in events)
        assert events[-1]['type'] == 'end' and events[-1]['error']
        assert len(posts) == 1
        assert len(client.get(base + '/assistant').json()['messages']) == 2
        assert checked[-2:] == [{'max_tokens': 131072}, {'max_tokens': 131072}]

        state['maximum'] = 131072
        state['narrow_on_skills'] = False
        probe.query(configs.resolve(saved['id'], 'agent'), manual=True)
        allowed_high = client.post(base + '/assistant/turns', json={
            'id': str(uuid4()), 'text': 'High fits 131072', 'modelId': saved['id'], 'runtime': 'default', 'thinking': 'high',
        })
        assert allowed_high.status_code == 200
        assert len(posts) == 2 and posts[1]['max_tokens'] == 131072

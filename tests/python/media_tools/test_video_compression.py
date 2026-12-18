"""Real FFmpeg and durable tool service acceptance for video compression."""
import asyncio
import hashlib
import subprocess
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5

import pytest

from opendirector.agent.context import RunContext
from opendirector.agent.decisions import DecisionStore, PlanAdjustInput, PlanConfirmInput, UpdatePlanInput, step_operation_id
from opendirector.agent.gateway import ToolGateway
from opendirector.agent.tools import AgentTools
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.application.media_tools.tool_tasks import ToolTasks
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.media import processing as media
from test_tool_tasks import project, upload, mp4

pytestmark = pytest.mark.cpu


def test_compression_via_agent_keeps_source_and_publishes_new_asset(project):
    store, pid, session = project
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=1280x720:rate=24',
        '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '1.25', '-c:v', 'libx264',
        '-crf', '0', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-f', 'mp4', '-movflags',
        'frag_keyframe+empty_moov', 'pipe:1'], capture_output=True, check=True).stdout
    source = upload(store, pid, session, 'source.mp4', raw)
    configs = ModelConfigs(store.local.repository)
    assets = CreationToolAssets(store)

    async def go():
        service = ToolTasks(store.local, configs, assets, projects=store)
        business = AgentTools(store, SimpleNamespace(tool_tasks=service), configs)
        task_id = str(uuid4())
        args = dict(taskId=task_id, sourceAssetId=source, preset='preview')
        async def call(name, arguments):
            return await business.execute(UUID(pid), uuid4(), session, str(uuid4()), name, arguments, [], None)
        try:
            first = await call('video_compress', args)
            assert first['status'] in {'queued', 'running', 'succeeded'}
            await asyncio.gather(*service.jobs.values())
            done = await call('compression_task', dict(taskId=task_id, action='get'))
            assert done['status'] == 'succeeded', done
            replay = await call('video_compress', args)
            assert replay['outputs'] == done['outputs']
            assert len(service.list(pid)) == 1
            result = assets.read_bytes(pid, done['outputs'][0]['id'])
            assert len(result) < len(raw)
            with media.Workspace() as work:
                info = media.video_info(work.write('out.mp4', result))
            assert info['height'] == 480 and info['width'] in {852, 854}
            assert info['fps'] == 24 and info['hasAudio']
            assert abs(info['duration'] - 1.25) < 0.1
            placed = await call('compression_task', dict(taskId=task_id, action='publish'))
            assert placed['placement'] == 'placed'
            assert hashlib.sha256(assets.read_bytes(pid, source)).digest() == hashlib.sha256(raw).digest()
            assert done['outputs'][0]['id'] != source
        finally:
            await service.close()
    asyncio.run(go())


@pytest.mark.parametrize('tracked_auto', [False, True])
def test_compression_rejects_bad_preset_before_acceptance_and_does_not_upscale(project, tracked_auto):
    store, pid, session = project
    source = upload(store, pid, session, 'silent.mp4', mp4(size='64x36'))
    configs = ModelConfigs(store.local.repository)
    assets = CreationToolAssets(store)

    async def go():
        service = ToolTasks(store.local, configs, assets, projects=store)
        business = AgentTools(store, SimpleNamespace(tool_tasks=service), configs)
        project_id, turn = UUID(pid), uuid4()
        gateway = ToolGateway(business, RunContext(runtime='codex', project_id=project_id, turn_id=turn,
            session=session, directory=store.local.repository, config=None, messages=[], selected_skills=[]))
        try:
            if tracked_auto:
                business.decisions.begin_task(project_id, uuid5(project_id, 'assistant'), turn,
                                              mode='auto', runtime='codex', referenced_asset_ids=[])
                planned = await gateway.call('plan', 'update_plan', {'summary': 'Compress the source'})
                assert planned.error is None and planned.value['status'] == 'running'
            with pytest.raises(ProjectError) as error:
                await service.submit(pid, dict(id=str(uuid4()), tool='video-compress',
                    sourceAssetIds=[source], parameters={'preset': 'invalid'}), session)
            assert error.value.code == 'video_compression_preset'
            assert service.list(pid) == []
            args = {'taskId': str(uuid4()), 'sourceAssetId': source, 'preset': 'small'}
            rejected = await gateway.call('compress', 'video_compress', {**args, 'preset': 'invalid'})
            assert rejected.value['code'] == 'video_compression_preset' and rejected.release_id
            assert service.list(pid) == []
            accepted = await gateway.call('compress', 'video_compress', args)
            assert accepted.error is None and accepted.value['status'] in {'queued', 'running', 'succeeded'}
            assert (await gateway.call('compress', 'video_compress', args)).value == accepted.value
            assert (await gateway.call('compress', 'video_compress', {**args, 'preset': 'preview'})).value['code'] == 'command_conflict'
            assert [task['id'] for task in service.list(pid)] == [args['taskId']]
            await asyncio.gather(*service.jobs.values())
            done = service.get(pid, args['taskId'])
            assert done['status'] == 'succeeded', done
            with media.Workspace() as work:
                info = media.video_info(work.write('out.mp4', assets.read_bytes(pid, done['outputs'][0]['id'])))
            assert (info['width'], info['height']) == (64, 36) and not info['hasAudio']
            assert next(t for t in service.catalog()['tools'] if t['id'] == 'video-compress')['available']
        finally:
            await gateway.close()
            await service.close()
    asyncio.run(go())


@pytest.mark.parametrize('mutation', ['submit', 'cancel', 'publish'])
def test_revoked_execution_cannot_mutate_a_tool_task(project, monkeypatch, mutation):
    store, pid, session = project
    source = upload(store, pid, session, 'source.mp4', mp4())
    config = ModelConfigs(store.local.repository)
    project_id = UUID(pid)
    logical_task = uuid4()

    async def go():
        service = ToolTasks(store.local, config, CreationToolAssets(store), projects=store)
        business = AgentTools(store, SimpleNamespace(tool_tasks=service), config)
        decisions = business.decisions
        decisions.begin_task(project_id, uuid5(project_id, 'assistant'), logical_task,
                             mode='ask', runtime='codex', referenced_asset_ids=[])
        decisions.save_plan(project_id, logical_task, UpdatePlanInput(summary='Compress a video'))

        def approve(revision):
            claim = decisions.claim_plan_execution(project_id, session, logical_task, PlanConfirmInput(planRevision=revision))
            turn = UUID(claim['continuationId'])
            decisions.mark_model_dispatched(project_id, logical_task, turn)
            return ToolGateway(business, RunContext(
                runtime='codex', project_id=project_id, turn_id=turn, session=session, directory=store.local.repository,
                config=None, messages=[], selected_skills=[], mode='ask', task_id=logical_task, task_stage='executing',
            ))

        old = approve(1)
        decisions.adjust_plan(project_id, session, logical_task, PlanAdjustInput(planRevision=1, prompt='Compress the source clip'))
        current = approve(2)
        task_id = str(uuid4())
        submission = {'taskId': task_id, 'sourceAssetId': source, 'preset': 'preview'}
        try:
            if mutation == 'submit':
                denied = await old.call('same-identity', 'video_compress', submission)
                assert denied.error and denied.value['code'] == 'plan_confirmation_required'
                assert not service.list(pid)
            admitted = await current.call('same-identity', 'video_compress', submission)
            assert admitted.error is None and admitted.value['id'] == task_id
            if mutation == 'cancel':
                denied = await old.call('cancel', 'compression_task', {'action': 'cancel', 'taskId': task_id})
                assert denied.error and denied.value['code'] == 'plan_confirmation_required'
                assert not service.get(pid, task_id).get('cancelRequested')
            await asyncio.gather(*service.jobs.values())
            visible = await old.call('get', 'compression_task', {'action': 'get', 'taskId': task_id})
            assert visible.error is None and visible.value['status'] == 'succeeded'
            if mutation == 'cancel':
                task = decisions.get_task(project_id, logical_task)
                operation = step_operation_id(task, task['plan']['steps'][0])
                with monkeypatch.context() as failure:
                    def lose_noop(*args):
                        raise OSError('Lost the no-op cancellation receipt')
                    failure.setattr(decisions, 'record_accepted_receipt', lose_noop)
                    missing = await current.call(f'cli:{operation}', 'compression_task', {'action': 'cancel', 'taskId': task_id})
                    assert missing.error and not missing.retryable
                assert decisions.get_task(project_id, logical_task)['pendingWrites']
                reopened = DecisionStore(CreationProjects(LocalProjects(store.local.repository)))
                recovered = reopened.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
                assert not recovered['pendingWrites']
                cancellation = next(entry for entry in recovered['acceptedReceipts'] if entry['callId'] == f'cli:{operation}')
                assert cancellation['status'] == 'noop' and service.get(pid, task_id)['status'] == 'succeeded'
            if mutation == 'publish':
                denied = await old.call('publish', 'compression_task', {'action': 'publish', 'taskId': task_id})
                assert denied.error and denied.value['code'] == 'plan_confirmation_required'
                assert service.get(pid, task_id)['placement'] == visible.value['placement']
                allowed = await current.call('publish', 'compression_task', {'action': 'publish', 'taskId': task_id})
                assert allowed.error is None and allowed.value['placement'] == 'placed'
        finally:
            await old.close()
            await current.close()
            await service.close()

    asyncio.run(go())


@pytest.mark.parametrize(('mode', 'loss'), [
    ('ask', 'none'), ('ask', 'after_task_admission'), ('auto', 'none'), ('auto', 'worker_failure'),
    ('auto', 'after_task_admission'),
])
def test_explicit_compression_receipt_follows_durable_task_and_replays(project, monkeypatch, mode, loss):
    store, pid, session = project
    project_id, task_id = UUID(pid), uuid4()
    source = upload(store, pid, session, 'source.mp4', mp4())
    config = ModelConfigs(store.local.repository)

    async def go():
        service = ToolTasks(store.local, config, CreationToolAssets(store), projects=store)
        business = AgentTools(store, SimpleNamespace(tool_tasks=service), config)
        decisions = business.decisions
        decisions.begin_task(project_id, uuid5(project_id, 'assistant'), task_id,
                             mode=mode, runtime='codex', referenced_asset_ids=[])
        decisions.save_plan(project_id, task_id, UpdatePlanInput(summary='Compress', steps=['Compress source']))
        if mode == 'ask':
            claim = decisions.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=1))
            turn_id = UUID(claim['continuationId'])
            decisions.mark_model_dispatched(project_id, task_id, turn_id)
        else:
            turn_id = task_id
        task = decisions.get_task(project_id, task_id)
        operation = str(step_operation_id(task, task['plan']['steps'][0]))
        if loss == 'worker_failure':
            def fail_compression(*args):
                raise ProjectError('compression failed', 422)
            monkeypatch.setattr('opendirector.application.media_tools.tool_video_compression._compress', fail_compression)
        waiting_stage = 'waiting_jobs' if mode == 'ask' else 'completed'
        call_id = f'cli:{operation}'
        args = {'taskId': operation, 'sourceAssetId': source, 'preset': 'preview'}
        run, start = service._run, asyncio.Event()

        async def await_dispatch(*args):
            await start.wait()
            await run(*args)

        async def call(arguments):
            return await business.execute(project_id, turn_id, session, call_id, 'video_compress', arguments, [], None)

        monkeypatch.setattr(service, '_run', await_dispatch)
        try:
            if loss == 'after_task_admission':
                with monkeypatch.context() as failure:
                    def interrupted(*args, **kwargs):
                        raise OSError('Failed before saving the agent receipt')
                    failure.setattr(decisions, 'record_accepted_receipt', interrupted)
                    with pytest.raises(OSError):
                        await call(args)
                pending, = decisions.get_task(project_id, task_id)['pendingWrites']
                assert pending['dispatchState'] == 'dispatched'
                if mode == 'auto':
                    waiting_stage = 'running'
                    active = decisions.public_state(project_id, uuid5(project_id, 'assistant'), turn_id)['tasks'][0]
                    assert active['pendingWrites'] == [pending] and not active['acceptedReceipts']
                    with pytest.raises(ProjectError) as unknown:
                        await call(args)
                    assert unknown.value.code == 'continuation_status_unknown'
                    with pytest.raises(ProjectError) as conflict:
                        await call({**args, 'taskId': str(uuid4())})
                    assert conflict.value.code == 'command_conflict'
            else:
                first = await call(args)
                assert first['status'] == 'queued'
                restored = CreationProjects(LocalProjects(store.local.repository))
                business = AgentTools(restored, SimpleNamespace(tool_tasks=service), config)
                assert await call(args) == first
                with pytest.raises(ProjectError) as conflict:
                    await call({**args, 'taskId': str(uuid4())})
                assert conflict.value.code == 'command_conflict'
                waiting = decisions.finalize_segment(project_id, turn_id, reply_text='Accepted', segment_status='complete')
                assert waiting['stage'] == waiting_stage
            reopened = DecisionStore(CreationProjects(LocalProjects(store.local.repository)))
            waiting = reopened.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
            assert waiting['stage'] == waiting_stage
            assert waiting['plan']['steps'][0]['status'] == 'in_progress'
            assert not waiting['pendingWrites']
            assert [(entry['status'], entry['receipt']['toolTaskId']) for entry in waiting['acceptedReceipts']] == [('accepted', operation)]
            if waiting_stage == 'running':
                business = AgentTools(reopened.projects, SimpleNamespace(tool_tasks=service), config)
                assert await call(args) == waiting['acceptedReceipts'][0]['receipt']['result']
                with pytest.raises(ProjectError) as conflict:
                    await call({**args, 'taskId': str(uuid4())})
                assert conflict.value.code == 'command_conflict'
                reopened.finalize_segment(project_id, turn_id, reply_text='Recovered', segment_status='complete')
            start.set()
            await asyncio.gather(*service.jobs.values())
            failed = loss == 'worker_failure'
            assert service.get(pid, operation)['status'] == ('failed' if failed else 'succeeded')
            finished = reopened.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
            assert finished['stage'] == 'completed'
            assert finished['plan']['steps'][0]['status'] == ('failed' if failed else 'completed')
            assert decisions.get_task(project_id, task_id) == finished
            assert [item['id'] for item in service.list(pid)] == [operation]
        finally:
            start.set()
            await service.close()

    asyncio.run(go())


@pytest.mark.parametrize(('mode', 'interruption'), [
    ('ask', None), ('ask', 'after_task_ack'), ('ask', 'before_task_ack'), ('ask', 'before_publication_link'),
    ('auto', None),
])
def test_known_compression_publish_refusal_can_retry_after_completion(project, monkeypatch, mode, interruption):
    store, pid, session = project
    project_id, task_id = UUID(pid), uuid4()
    config = ModelConfigs(store.local.repository)
    source = upload(store, pid, session, 'source.mp4', mp4())

    async def go():
        service = ToolTasks(store.local, config, CreationToolAssets(store), projects=store)
        business = AgentTools(store, SimpleNamespace(tool_tasks=service), config)
        decisions = business.decisions
        media_task = str(uuid4())
        run, start = service._run, asyncio.Event()

        async def wait_to_process(*args):
            await start.wait()
            await run(*args)

        monkeypatch.setattr(service, '_run', wait_to_process)
        await service.submit(pid, {'id': media_task, 'tool': 'video-compress', 'sourceAssetIds': [source],
                                   'parameters': {'preset': 'preview'}}, session)
        decisions.begin_task(project_id, uuid5(project_id, 'assistant'), task_id,
                             mode=mode, runtime='codex', referenced_asset_ids=[])
        saved = decisions.save_plan(project_id, task_id, UpdatePlanInput(
            summary='Publish the compressed video', steps=['Publish video'],
        ))
        turn = task_id
        if mode == 'ask':
            saved = decisions.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=1))
            turn = UUID(saved['continuationId'])
            decisions.mark_model_dispatched(project_id, task_id, turn)
        operation = step_operation_id(saved['task'], saved['task']['plan']['steps'][0])
        context = RunContext(runtime='codex', project_id=project_id, turn_id=turn, session=session,
            directory=store.local.repository, config=None, messages=[], selected_skills=[], mode=mode,
            task_stage=saved['task']['stage'])
        gateway = ToolGateway(business, context)
        call_id, arguments = f'cli:{operation}', {'taskId': media_task, 'action': 'publish'}
        try:
            refused = await gateway.call(call_id, 'compression_task', arguments)
            fresh = ToolGateway(business, context)
            try:
                conflict = await fresh.call(call_id, 'execute_command', {
                    'type': 'asset.writeText', 'payload': {'name': 'other.md', 'text': 'Unexpected'},
                })
                assert conflict.error and conflict.value['code'] == 'command_conflict'
                assert len(store.snapshot(project_id).assets) == 1
            finally:
                await fresh.close()
            assert refused.error and refused.retryable and not refused.release_id
            reopened = DecisionStore(CreationProjects(LocalProjects(store.local.repository)))
            current = reopened.public_state(project_id, uuid5(project_id, 'assistant'), active_turn_id=turn)['tasks'][0]
            assert not current['pendingWrites'] and not store.snapshot(project_id).canvasItems
            assert current['acceptedReceipts'][0]['retryable']
            assert (await gateway.call(call_id, 'compression_task', {**arguments, 'action': 'cancel'})).value['code'] == 'command_conflict'
            start.set()
            await asyncio.gather(*service.jobs.values())
            if interruption:
                with monkeypatch.context() as failure:
                    if interruption in {'before_task_ack', 'before_publication_link'}:
                        change = service._change

                        def fail_to_record(project_id, task_id, updates, session=None):
                            if (
                                interruption == 'before_task_ack' and updates.get('placement') == 'placed'
                                or interruption == 'before_publication_link' and 'publicationOperations' in updates
                            ):
                                raise OSError('Interrupted before saving publication evidence')
                            return change(project_id, task_id, updates, session=session)

                        failure.setattr(service, '_change', fail_to_record)
                    else:
                        place = service.placement

                        def committed_without_ack(*args, **kwargs):
                            place(*args, **kwargs)
                            raise OSError('Response lost after publishing')

                        failure.setattr(service, 'placement', committed_without_ack)
                    failure_result = await gateway.call(call_id, 'compression_task', arguments)
                    assert failure_result.error and failure_result.retryable == (interruption == 'before_publication_link')
                if interruption == 'before_publication_link':
                    assert not service.get(pid, media_task).get('publicationOperations')
                    assert not store.snapshot(project_id).canvasItems
                    current = reopened.public_state(project_id, uuid5(project_id, 'assistant'), active_turn_id=turn)['tasks'][0]
                    assert not current['pendingWrites'] and current['acceptedReceipts'][0]['retryable']
                else:
                    assert decisions.get_task(project_id, task_id)['pendingWrites']
                    assert len(store.snapshot(project_id).canvasItems) == 1
                if interruption == 'before_task_ack':
                    assert service.get(pid, media_task)['placement'] == 'pending'
                    node = store.snapshot(project_id).canvasItems[0]
                    hidden = store.execute(parse_command(dict(
                        commandId=uuid4(), projectId=project_id, type='canvas.hide', payload=dict(itemId=node.id),
                        expectedVersions=[dict(objectType='canvas_item', id=node.id, revision=node.revision)],
                    )), session=session)
                    assert hidden.status == 'applied'
            if interruption in {None, 'before_publication_link'}:
                placed = await gateway.call(call_id, 'compression_task', arguments)
                assert placed.error is None and placed.value['placement'] == 'placed'
            if mode == 'auto':
                decisions.finalize_segment(project_id, turn, reply_text='Published', segment_status='completed')
            restored = reopened.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
            assert restored['stage'] == 'completed' and restored['plan']['steps'][0]['status'] == 'completed'
            assert not restored['pendingWrites'] and len(store.snapshot(project_id).canvasItems) == 1
            assert [entry['status'] for entry in restored['acceptedReceipts']] == ['applied']
            if interruption == 'before_task_ack':
                accepted = restored['acceptedReceipts'][0]
                published = accepted['receipt']['result']
                assert published['outputs'][0]['canvasItemId'] == str(node.id)
                cursor = store.snapshot(project_id).eventCursor
                repeated = service.placement(
                    pid, media_task, 'placed', session, policy='explicit', operation_id=UUID(accepted['commandId']),
                )
                assert repeated['placement'] == 'placed'
                assert store.snapshot(project_id).eventCursor == cursor
                assert not store.snapshot(project_id).canvasItems[0].visible
        finally:
            start.set()
            await gateway.close()
            await service.close()

    asyncio.run(go())


@pytest.mark.parametrize('lose_refusal', [False, True])
def test_existing_media_task_with_different_identity_cannot_be_recovered_as_accepted(project, monkeypatch, lose_refusal):
    store, pid, session = project
    project_id, task_id = UUID(pid), uuid4()
    config = ModelConfigs(store.local.repository)
    source = upload(store, pid, session, 'source.mp4', mp4())

    async def go():
        service = ToolTasks(store.local, config, CreationToolAssets(store), projects=store)
        tools = AgentTools(store, SimpleNamespace(tool_tasks=service), config)
        decisions = tools.decisions
        decisions.begin_task(project_id, uuid5(project_id, 'assistant'), task_id,
                             mode='ask', runtime='codex', referenced_asset_ids=[])
        decisions.save_plan(project_id, task_id, UpdatePlanInput(summary='Compress video', steps=['Compress video']))
        approval = decisions.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=1))
        turn = UUID(approval['continuationId'])
        decisions.mark_model_dispatched(project_id, task_id, turn)
        operation = str(step_operation_id(approval['task'], approval['task']['plan']['steps'][0]))
        await service.submit(pid, {'id': operation, 'tool': 'video-compress', 'sourceAssetIds': [source],
                                   'parameters': {'preset': 'preview'}, 'modelConfigIds': {'video': str(uuid4())}}, session)
        try:
            with monkeypatch.context() as drop:
                if lose_refusal:
                    def lose_agent_acknowledgement(*args):
                        raise OSError('Failure before recording the business rejection')
                    drop.setattr(decisions, 'record_pre_write_failure', lose_agent_acknowledgement)
                with pytest.raises(OSError if lose_refusal else ProjectError):
                    await tools.execute(project_id, turn, session, f'cli:{operation}', 'video_compress', {
                        'taskId': operation, 'sourceAssetId': source, 'preset': 'preview',
                    }, [], None, 'codex')
            reopened = DecisionStore(CreationProjects(LocalProjects(store.local.repository)))
            restored = reopened.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
            assert not restored['pendingWrites']
            assert [entry['status'] for entry in restored['acceptedReceipts']] == ['rejected']
            assert [task['id'] for task in service.list(pid)] == [operation]
        finally:
            await service.close()

    asyncio.run(go())

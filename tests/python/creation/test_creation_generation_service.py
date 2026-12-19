"""Provider doubles exercise the real durable runtime, files and restart path."""
import asyncio
from io import BytesIO
from threading import Event
from uuid import UUID, uuid4

import anyio
import pytest
from PIL import Image

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.creation.creation_canvas import asset_ref, resolved_inputs
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.generation import PromptText
from opendirector.domain.media.image_presets import FOUR_VIEW_FACE_EMPHASIS, FOUR_VIEW_FACE_TEXT, FOUR_VIEW_TEXT, PRESETS
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from test_creation_canvas_service import project, media, send, text_material, ver


pytestmark = pytest.mark.cpu


@pytest.fixture
def anyio_backend():
    return 'asyncio'


class Provider:
    def __init__(self):
        self.calls = []
        self.started = asyncio.Event()
        self.finish = asyncio.Event()

    def validate(self, kind, config):
        pass

    async def generate(self, config, task, submitted):
        self.calls.append(task)
        self.started.set()
        await self.finish.wait()
        return 'md', b'Actual generated text'


def runtime(project, provider):
    store, _, _ = project
    configs = ModelConfigs(store.local.repository)
    config = configs.save('agent', 'http://127.0.0.1:12345/v1', 'test-agent', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none')
    return CreationGeneration(store, configs, provider), config


def configure(project, config):
    store, pid, session = project
    target, spec = media(project)
    changed = spec.model_copy(update={'prompt': 'Use the source', 'modelConfigId': UUID(config['id'])})
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)], spec=changed).status == 'applied'
    return target, store.snapshot(pid).generationSpecs[-1]


@pytest.mark.anyio
async def test_batch_accepts_original_draft_atomically_before_workers(project, monkeypatch):
    store, pid, session = project
    runner, config = runtime(project, Provider())
    target, spec = configure(project, config)
    batch_id = uuid4()
    observed = []

    async def recover(project_id, job_id, *, queued_only):
        assert queued_only
        snapshot = store.snapshot(project_id)
        assert len(snapshot.jobs) == 2
        assert snapshot.generationSpecs[-1].purpose == 'generation'
        observed.append(job_id)

    monkeypatch.setattr(runner, 'recover', recover)
    def submit(expected_spec, expected_item):
        return parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=[ver('canvas_item', expected_item), ver('generation_spec', expected_spec)],
            payload=dict(specId=spec.id, expectedSpecRevision=expected_spec.revision, originItemId=target.id,
                         batchId=batch_id, batchCount=2)))

    command = submit(spec, target)
    receipt = await runner.execute(command, session=session)
    assert receipt.status == 'accepted'
    jobs = store.snapshot(pid).jobs
    assert len(set(receipt.jobIds)) == len(observed) == 2
    assert {str(job.id) for job in jobs} == set(observed)
    assert {job.batchId for job in jobs} == {batch_id}
    assert sorted(job.adoptionPolicy for job in jobs) == ['candidate_only', 'if_current']
    assert {job.adoptionPolicy: job.showAdditionalResult for job in jobs} == {
        'if_current': False, 'candidate_only': True,
    }
    assert len({job.inputFingerprint for job in jobs}) == 1
    assert (await runner.execute(command, session=session)).jobIds == receipt.jobIds
    assert store.snapshot(pid).jobs == jobs

    observed.clear()
    rejected = await runner.execute(submit(spec, target), session=session)
    assert rejected.status == 'rejected'
    assert any(issue.code == 'revision_conflict' for issue in rejected.issues)
    assert not observed
    assert store.snapshot(pid).jobs == jobs


@pytest.mark.anyio
async def test_execute_dispatches_prepared_batch_once_after_reopen(project):
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    target, spec = configure(project, config)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id,
                     batchId=uuid4(), batchCount=2)))
    accepted = runner.prepare(command, session=session)
    assert accepted.status == 'accepted' and len(accepted.jobIds) == 2
    assert not provider.calls
    assert all(job.status == job.phase == 'queued' for job in store.snapshot(pid).jobs)
    await runner.close()

    runner = CreationGeneration(store, runner.configs, provider)
    try:
        receipts = await asyncio.gather(*(runner.execute(command, session=session) for _ in range(2)))
        assert receipts == [accepted, accepted]
        await asyncio.wait_for(provider.started.wait(), 2)
        provider.finish.set()
        jobs = [await asyncio.wait_for(runner.wait_for_job(pid, job_id), 5) for job_id in accepted.jobIds]
        assert all(job.status == 'succeeded' for job in jobs)
        assert await runner.execute(command, session=session) == accepted
        assert sorted(task['id'] for task in provider.calls) == sorted(map(str, accepted.jobIds))
        assert {job.id for job in store.snapshot(pid).jobs} == set(accepted.jobIds)
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('boundary', ['before_recover', 'before_claim'])
async def test_receipt_replay_does_not_dispatch_after_peer_records_failure(project, monkeypatch, boundary):
    store, pid, session = project
    provider = Provider()
    provider.finish.set()
    runner, config = runtime(project, provider)
    peer = CreationGeneration(store, runner.configs, provider)
    target, spec = configure(project, config)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    accepted = runner.prepare(command, session=session)
    assert accepted.status == 'accepted'
    job_id, = accepted.jobIds
    recover = runner.recover
    launch = runner._launch

    async def recover_after_peer(project_id, job_id, *args, **kwargs):
        peer._record_dispatch_failure(project_id, job_id)
        return await recover(project_id, job_id, *args, **kwargs)

    def launch_after_peer(task, *args, **kwargs):
        peer._record_dispatch_failure(task['projectId'], task['id'])
        return launch(task, *args, **kwargs)

    if boundary == 'before_recover':
        monkeypatch.setattr(runner, 'recover', recover_after_peer)
    else:
        monkeypatch.setattr(runner, '_launch', launch_after_peer)
    try:
        assert await runner.execute(command, session=session) == accepted
        job = await asyncio.wait_for(runner.wait_for_job(pid, job_id), 5)
        assert job.status == 'interrupted' and job.errorDetails.stage == 'prepare'
        assert not provider.calls
    finally:
        await runner.close()
        await peer.close()


@pytest.mark.anyio
async def test_dispatch_failure_checkpoint_does_not_interrupt_peer_claim(project, monkeypatch):
    store, pid, session = project
    provider = Provider()
    provider.finish.set()
    runner, config = runtime(project, provider)
    peer = CreationGeneration(store, runner.configs, provider)
    target, spec = configure(project, config)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    accepted = runner.prepare(command, session=session)
    assert accepted.status == 'accepted'
    job_id, = accepted.jobIds
    task = runner.task
    snapshots = []
    reads = 0

    def record_from_peer_during_dispatch(job):
        nonlocal reads
        reads += 1
        if reads == 2:
            peer._record_dispatch_failure(pid, job_id)
            snapshots.append(peer.get_job(pid, job_id))
        return task(job)

    monkeypatch.setattr(runner, 'task', record_from_peer_during_dispatch)
    try:
        assert await runner.execute(command, session=session) == accepted
        job = await asyncio.wait_for(runner.wait_for_job(pid, job_id), 5)
        assert len(snapshots) == 1 and snapshots[0].status == 'queued'
        assert job.status == 'succeeded'
        assert [task['id'] for task in provider.calls] == [str(job_id)]
    finally:
        await runner.close()
        await peer.close()


@pytest.mark.anyio
@pytest.mark.parametrize('checkpoint_fails', [False, True], ids=['recorded', 'storage_unavailable'])
async def test_batch_dispatch_failure_returns_original_receipt_for_pending_cancel(project, monkeypatch, checkpoint_fails):
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    target, spec = configure(project, config)
    attempted = []
    first_dispatch = asyncio.Event()
    release_first = asyncio.Event()
    recover = runner.recover

    async def dispatch(project_id, job_id, *args, **kwargs):
        attempted.append(job_id)
        if len(attempted) == 1:
            first_dispatch.set()
            await release_first.wait()
            raise TimeoutError('first dispatch failed')
        return await recover(project_id, job_id, *args, **kwargs)

    monkeypatch.setattr(runner, 'recover', dispatch)
    if checkpoint_fails:
        def checkpoint(_project_id, _job_id):
            raise OSError('dispatch failure cannot be persisted')

        monkeypatch.setattr(runner, '_record_dispatch_failure', checkpoint)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id,
                     batchId=uuid4(), batchCount=2)))
    pending = asyncio.create_task(runner.execute(command, session=session))
    tasks = [pending]
    try:
        await asyncio.wait_for(first_dispatch.wait(), 5)
        committed = store.replay(command)
        assert committed.status == 'accepted' and len(committed.jobIds) == 2
        assert not pending.done()
        duplicate = asyncio.create_task(runner.execute(command, session=session))
        tasks.append(duplicate)
        release_first.set()
        receipt = await asyncio.wait_for(pending, 5)
        assert receipt == committed
        assert await asyncio.wait_for(duplicate, 5) == committed
        assert attempted == [str(job_id) for job_id in receipt.jobIds]
        failed = runner.get_job(pid, receipt.jobIds[0])
        assert failed.phase == 'queued'
        if checkpoint_fails:
            assert failed.status == 'queued' and failed.errorDetails is None
        else:
            assert failed.status == 'interrupted'
            assert failed.resumeAllowed and failed.errorDetails.stage == 'prepare'
        await asyncio.wait_for(provider.started.wait(), 5)
        for job_id in receipt.jobIds:
            cancel = parse_command(dict(commandId=uuid4(), projectId=pid, type='job.cancel',
                                        expectedVersions=[ver('job', runner.get_job(pid, job_id))],
                                        payload=dict(jobId=job_id)))
            assert (await runner.execute(cancel, session=session)).status == 'applied'
        assert await runner.execute(command, session=session) == receipt
        assert attempted == [str(job_id) for job_id in receipt.jobIds]
        jobs = store.snapshot(pid).jobs
        assert {job.id for job in jobs} == set(receipt.jobIds)
        assert all(job.status == 'cancelled' and job.cancelRequested and not job.resumeAllowed for job in jobs)
        assert len(provider.calls) <= 1
    finally:
        release_first.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await runner.close()


@pytest.mark.anyio
async def test_peer_replay_does_not_reconcile_a_live_dispatch_reservation(project, monkeypatch):
    store, pid, session = project
    provider = Provider()
    provider.finish.set()
    runner, config = runtime(project, provider)
    peer = CreationGeneration(CreationProjects(LocalProjects(store.local.repository)), runner.configs, provider)
    target, spec = configure(project, config)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    started = asyncio.Event()
    proceed = asyncio.Event()
    run = runner._run

    async def delay_worker(*args):
        started.set()
        await proceed.wait()
        return await run(*args)

    monkeypatch.setattr(runner, '_run', delay_worker)
    try:
        receipt = await runner.execute(command, session=session)
        job_id, = receipt.jobIds
        await asyncio.wait_for(started.wait(), 5)
        await peer.start()
        assert await peer.execute(command, session=session) == receipt
        assert peer.get_job(pid, job_id).status == 'queued'
        assert not provider.calls
        proceed.set()
        job = await asyncio.wait_for(runner.wait_for_job(pid, job_id), 5)
        assert job.status == 'succeeded'
        assert [task['id'] for task in provider.calls] == [str(job_id)]
    finally:
        proceed.set()
        await runner.close()
        await peer.close()


@pytest.mark.anyio
@pytest.mark.parametrize('entry', ['replay', 'startup'])
@pytest.mark.parametrize('checkpoint_fails', [False, True], ids=['recorded', 'catalog_unavailable'])
async def test_failed_dispatch_cannot_submit_from_a_new_runner(project, monkeypatch, entry, checkpoint_fails):
    store, pid, session = project
    provider = Provider()
    provider.finish.set()
    runner, config = runtime(project, provider)
    target, spec = configure(project, config)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))

    async def dispatch(*args, **kwargs):
        raise TimeoutError('first dispatch failed before launch')

    def checkpoint(*args, **kwargs):
        raise OSError('catalog unavailable during failure checkpoint')

    monkeypatch.setattr(runner, 'recover', dispatch)
    if checkpoint_fails:
        monkeypatch.setattr(runner, '_record_dispatch_failure', checkpoint)
    try:
        receipt = await runner.execute(command, session=session)
        assert receipt.status == 'accepted'
        job_id, = receipt.jobIds
        assert runner.get_job(pid, job_id).status == ('queued' if checkpoint_fails else 'interrupted')
        assert not provider.calls
    finally:
        await runner.close()

    reopened = CreationProjects(LocalProjects(store.local.repository))
    peer_provider = Provider()
    peer_provider.finish.set()
    peer = CreationGeneration(reopened, runner.configs, peer_provider)
    try:
        if entry == 'replay':
            assert await peer.execute(command, session=session) == receipt
        else:
            await peer.start()
        await asyncio.wait_for(peer.wait_for_job(pid, job_id), 5)
        assert not peer_provider.calls
        restored = peer.get_job(pid, job_id)
        assert restored.status == 'interrupted' and restored.resumeAllowed
        assert [job.id for job in reopened.snapshot(pid).jobs] == [job_id]
        await peer.recover(pid, str(job_id), explicit=True, wait=True)
        assert peer.get_job(pid, job_id).status == 'succeeded'
        assert [task['id'] for task in peer_provider.calls] == [str(job_id)]
    finally:
        await peer.close()


@pytest.mark.anyio
async def test_abandoned_dispatch_checkpoint_failure_does_not_block_api_startup(project, monkeypatch, caplog):
    from httpx import ASGITransport, AsyncClient
    from opendirector_api.main import create_app

    store, pid, session = project
    provider = Provider()
    provider.finish.set()
    runner, config = runtime(project, provider)

    def submission(project):
        target, spec = configure(project, config)
        return parse_command(dict(commandId=uuid4(), projectId=project[1], type='generation.submit',
            expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
            payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))

    command = submission(project)

    async def interrupted_dispatch(*args, **kwargs):
        raise TimeoutError('first dispatch failed before launch')

    commit = CreationProjects.commit
    broken_job = None

    def unavailable_checkpoint(self, command, *args, **kwargs):
        if command.type == 'job.checkpoint' and command.projectId == pid and (
                broken_job is None or command.payload.job.id == broken_job):
            raise OSError('catalog unavailable during abandoned dispatch checkpoint')
        return commit(self, command, *args, **kwargs)

    monkeypatch.setattr(runner, 'recover', interrupted_dispatch)
    with monkeypatch.context() as patches:
        patches.setattr(CreationProjects, 'commit', unavailable_checkpoint)
        try:
            receipt = await runner.execute(command, session=session)
            assert receipt.status == 'accepted'
            broken_job, = receipt.jobIds
            marker = runner._dispatch_path(pid, broken_job, 'dispatch-pending')
            marker_bytes = marker.read_bytes()
            assert runner.get_job(pid, broken_job).status == 'queued'
            assert not provider.calls
        finally:
            await runner.close()

        healthy_id, healthy_session = uuid4(), str(uuid4())
        assert send(store, healthy_id, 'project.create', name='Healthy').status == 'applied'
        store.open(healthy_id, healthy_session)
        healthy = submission((store, healthy_id, healthy_session))

        fresh = create_app(LocalProjects(store.local.repository), generation_provider=provider)
        async with fresh.router.lifespan_context(fresh):
            async with AsyncClient(transport=ASGITransport(app=fresh), base_url='http://testserver',
                                   headers={'X-OpenDirector-Request': '1',
                                            'X-OpenDirector-Session': healthy_session}) as client:
                assert (await client.get('/api/health')).json() == {'status': 'ok'}
                result = await client.post(f'/api/creation/projects/{healthy_id}/commands',
                                           json=healthy.model_dump(mode='json'))
                assert result.status_code == 200, result.text
                healthy_job, = result.json()['jobIds']
                with anyio.fail_after(5):
                    while not any(str(job.id) == healthy_job and job.status == 'succeeded'
                                  for job in store.snapshot(healthy_id).jobs):
                        await anyio.sleep(0.02)

        assert [task['id'] for task in provider.calls] == [healthy_job]
        assert runner.get_job(pid, broken_job).status == 'queued'
        assert marker.read_bytes() == marker_bytes
        assert any('generation.dispatch_reconciliation_deferred' in record.message
                   and str(broken_job) in record.message and 'OSError' in record.message
                   for record in caplog.records)

    fresh = create_app(LocalProjects(store.local.repository), generation_provider=provider)
    async with fresh.router.lifespan_context(fresh):
        restored = runner.get_job(pid, broken_job)
        assert restored.status == 'interrupted' and restored.resumeAllowed
        assert [task['id'] for task in provider.calls] == [healthy_job]


@pytest.mark.anyio
@pytest.mark.parametrize('show', [False, True])
async def test_candidate_batch_preserves_explicit_placement_policy(project, monkeypatch, show):
    store, pid, session = project
    runner, config = runtime(project, Provider())
    target, spec = configure(project, config)

    async def recover(project_id, job_id, *, queued_only):
        assert queued_only
        return None

    monkeypatch.setattr(runner, 'recover', recover)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id,
                     batchId=uuid4(), batchCount=2, adoptionPolicy='candidate_only', showAdditionalResult=show)))

    receipt = await runner.execute(command, session=session)
    assert receipt.status == 'accepted'
    jobs = store.snapshot(pid).jobs
    assert len(jobs) == 2
    assert all(job.adoptionPolicy == 'candidate_only' and job.showAdditionalResult is show for job in jobs)


@pytest.mark.anyio
@pytest.mark.parametrize('peer_cancel', [False, True], ids=['local-running', 'peer-submit'])
async def test_cancel_wins_over_an_in_flight_running_checkpoint(project, monkeypatch, peer_cancel):
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    target, spec = configure(project, config)
    started = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()
    commit = store.commit
    controller = CreationGeneration(CreationProjects(store.local), runner.configs, provider) if peer_cancel else runner
    cancel = controller.cancel
    conflicts = []

    def hold_running_checkpoint(command, *args, **kwargs):
        if (command.type == 'job.checkpoint' and command.payload.job.status == 'running'
                and (not peer_cancel or command.payload.job.phase == 'submit')):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(10)
            receipt = commit(command, *args, **kwargs)
            conflicts.extend(issue.code for issue in receipt.issues)
            return receipt
        return commit(command, *args, **kwargs)

    async def release_after_cancelling(project_id, job_id, edit_session):
        # cancel() sends the worker's cancellation before it yields.
        loop.call_soon(release.set)
        await cancel(project_id, job_id, edit_session)

    monkeypatch.setattr(store, 'commit', hold_running_checkpoint)
    if not peer_cancel:
        monkeypatch.setattr(runner, 'cancel', release_after_cancelling)
    try:
        submit = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
            payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
        assert (await runner.execute(submit, session=session)).status == 'accepted'
        await asyncio.wait_for(started.wait(), 5)
        job = store.snapshot(pid).jobs[0]
        command = parse_command(dict(commandId=uuid4(), projectId=pid, type='job.cancel',
            expectedVersions=[ver('job', job)], payload=dict(jobId=job.id)))
        assert (await controller.execute(command, session=session)).status == 'applied'
        if peer_cancel:
            release.set()
            await asyncio.wait_for(runner.jobs[str(job.id)].future, 5)
        final = store.snapshot(pid).jobs[0]
        assert conflicts == ['revision_conflict']
        assert final.phase == 'queued'
        assert final.id == job.id and final.cancelRequested
        assert final.status == 'cancelled'
        assert not final.resumeAllowed
        assert not provider.calls
    finally:
        release.set()
        if peer_cancel:
            await controller.close()
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('preset_key, with_reference, face_emphasis, user_prompt, steps', [
    pytest.param('four-view', False, False, '蓝色外套和短发', (FOUR_VIEW_TEXT,), id='four-view-text'),
    pytest.param('four-view', False, True, '', (FOUR_VIEW_FACE_TEXT,), id='four-view-text-face-emphasis'),
    pytest.param('four-view', True, False, '', PRESETS['four-view'].prompts, id='four-view-reference'),
    pytest.param('four-view', 'duplicate', False, '', PRESETS['four-view'].prompts, id='four-view-duplicate-image'),
    pytest.param('four-view', True, True, '', (FOUR_VIEW_FACE_EMPHASIS,), id='four-view-reference-face-emphasis'),
    *(
        pytest.param(key, with_image, False, '' if with_image else '暖色调，主体偏左。',
                     preset.prompts if with_image else preset.text_prompts,
                     id=f'{key}-{"reference" if with_image else "text"}')
        for key, preset in PRESETS.items() if key != 'four-view'
        for with_image in (False, True)
    ),
])
async def test_image_preset_freezes_the_instructions_for_the_available_inputs(
    project, preset_key, with_reference, face_emphasis, user_prompt, steps,
):
    store, pid, session = project
    expected = steps[0] if len(steps) == 1 else '\n'.join([
        '按以下顺序逐张生成：', *(f'{index}. {step}' for index, step in enumerate(steps, 1)),
    ])

    class ImageProvider(Provider):
        async def generate(self, config, task, submitted):
            self.calls.append(task)
            image = BytesIO()
            Image.new('RGB', (32, 32), 'blue').save(image, 'PNG')
            return 'png', image.getvalue()

    provider = ImageProvider()
    configs = ModelConfigs(store.local.repository)
    config = configs.save('image', 'http://127.0.0.1:12345/v1', 'fixture-image', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none', capability_auto_check=False)
    runner = CreationGeneration(store, configs, provider)
    try:
        target, spec = media(project, kind='image')
        content = (PromptText(type='text', text=user_prompt),) if user_prompt else ()
        changed = spec.model_copy(update={'modelConfigId': UUID(config['id']), 'prompt': user_prompt,
            'promptContent': content,
            'parameters': spec.parameters.model_copy(update={'preset': preset_key, 'faceEmphasis': face_emphasis})})
        assert send(store, pid, 'generationSpec.update', session=session,
            versions=[ver('generation_spec', spec)], spec=changed).status == 'applied'
        if with_reference:
            image = BytesIO()
            Image.new('RGB', (32, 32), 'red').save(image, 'PNG')
            handle = uuid4()
            writer = CreationAssets(store).uploads.begin(pid, handle, session, 'reference.png', expected_kind='image')
            writer.write(image.getvalue())
            writer.finish()
            assert send(store, pid, 'asset.import', session=session, uploadHandle=handle,
                name='reference.png', expectedKind='image').status == 'applied'
            snapshot = store.snapshot(pid)
            linked = send(store, pid, 'reference.add', session=session, versions=[
                ver('canvas_item', snapshot.canvasItems[0]),
                ver('generation_spec', snapshot.generationSpecs[0])], reference=dict(
                id=uuid4(), projectId=pid, binding='pinned', source=asset_ref(snapshot.assets[0]),
                targetSpecId=spec.id))
            assert linked.status == 'applied', linked
            if with_reference == 'duplicate':
                source, _ = media(project, kind='image', title='Same image on canvas')
                materialized = send(store, pid, 'canvas.materialize', session=session,
                    versions=[ver('canvas_item', source)], itemId=source.id, asset=asset_ref(snapshot.assets[0]))
                assert materialized.status == 'applied', materialized
                snapshot = store.snapshot(pid)
                linked = send(store, pid, 'reference.add', session=session, versions=[
                    ver('canvas_item', snapshot.canvasItems[0]),
                    ver('generation_spec', snapshot.generationSpecs[0])], reference=dict(
                    id=uuid4(), projectId=pid, binding='follow_current', source=dict(id=source.id),
                    targetSpecId=spec.id, order=1))
                assert linked.status == 'applied', linked
        for _ in range(2):
            before = store.snapshot(pid)
            target, spec = before.canvasItems[0], before.generationSpecs[0]
            command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
                expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
                payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
            receipt = await runner.execute(command, session=session)
            assert receipt.status == 'accepted', receipt
            await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
            after = store.snapshot(pid)
            job = next(job for job in after.jobs if job.id in receipt.jobIds)
            assert job.status == 'succeeded' and job.adopted
            assert job.inputSnapshot.presetPrompt == expected
            assert after.generationSpecs[0].prompt == user_prompt
            assert after.generationSpecs[0].promptContent == content
        assert len(provider.calls) == 2
        for call in provider.calls:
            assert len(call['referenceIds']) == int(bool(with_reference))
            if face_emphasis:
                assert '眼睛、鼻子和嘴留在画外' in call['prompt']
                assert all(detail not in call['prompt'] for detail in ('卡通角色', '大头', '短颈', '无颈', '下巴'))
            assert ('参考图' in call['prompt']) == bool(with_reference)
            assert call['prompt'] == (f'{expected}\n\n{user_prompt}' if user_prompt else expected)
            assert call['promptContent'] == (
                [dict(type='text', text=expected + '\n\n'), dict(type='text', text=user_prompt)]
                if user_prompt else [dict(type='text', text=expected)])
    finally:
        await runner.close()



@pytest.mark.anyio
@pytest.mark.parametrize('title', ['Output.md', 'Output.md.md'])
async def test_result_registration_uses_one_extension_when_the_node_title_has_one(project, title):
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    try:
        target, spec = configure(project, config)
        assert send(store, pid, 'generationSpec.update', session=session,
            versions=[ver('generation_spec', spec)], spec=spec.model_copy(update={'prompt': title})).status == 'applied'
        spec = store.snapshot(pid).generationSpecs[-1]
        provider.finish.set()
        command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
            payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
        assert (await runner.execute(command, session=session)).status == 'accepted'
        await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
        snapshot = store.snapshot(pid)
        assert snapshot.jobs[0].status == 'succeeded'
        assert len(snapshot.assets) == 1
        assert snapshot.assets[0].name == 'Output.md'
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('hide_source_during', [False, True])
async def test_hidden_source_generation_frozen_history_restart_and_idempotent_command(project, hide_source_during):
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    source, asset = text_material(project)
    assert send(store, pid, 'canvas.hide', session=session,
        versions=[ver('canvas_item', source)], itemId=source.id).status == 'applied'
    target, spec = configure(project, config)
    ref_id = uuid4()
    assert send(store, pid, 'reference.add', session=session,
        versions=[ver('canvas_item', target), ver('generation_spec', spec)],
        reference=dict(id=ref_id, projectId=pid, binding='follow_current', source=dict(id=source.id), targetSpecId=spec.id)).status == 'applied'
    spec = store.snapshot(pid).generationSpecs[-1]
    assert send(store, pid, 'generationSpec.setPrompt', session=session, versions=[ver('generation_spec', spec)],
        specId=spec.id, prompt='Use ', promptContent=[dict(type='text', text='Use '),
            dict(type='reference', referenceId=ref_id)]).status == 'applied'
    snapshot = store.snapshot(pid)
    # Restore the original acceptance scenario: the source remains hidden
    # when the job is accepted, and its active reference is a real input.
    assert resolved_inputs(snapshot, spec.id)[0].asset.assetId == asset.id
    from opendirector.application.creation.creation_canvas import current_generation_inputs
    assert current_generation_inputs(snapshot, snapshot.generationSpecs[-1], None)[1][0].asset.assetId == asset.id
    assert not snapshot.canvasItems[0].visible
    target, spec = snapshot.canvasItems[-1], snapshot.generationSpecs[-1]
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    receipt = await runner.execute(command, session=session)
    assert receipt.status == 'accepted', receipt
    await asyncio.wait_for(provider.started.wait(), 3)
    frozen = store.snapshot(pid).jobs[0].inputSnapshot
    # Closing the canvas item is unrelated to the accepted task's lifetime.
    if hide_source_during:
        source = store.snapshot(pid).canvasItems[0]
        assert send(store, pid, 'canvas.show', session=session,
            versions=[ver('canvas_item', source)], item=source).status == 'applied'
        source = store.snapshot(pid).canvasItems[0]
        assert send(store, pid, 'canvas.hide', session=session,
            versions=[ver('canvas_item', source)], itemId=source.id).status == 'applied'
    assert send(store, pid, 'canvas.hide', session=session, versions=[ver('canvas_item', target)], itemId=target.id).status == 'applied'
    provider.finish.set()
    await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
    snapshot = store.snapshot(pid)
    assert snapshot.jobs[0].status == 'succeeded', snapshot.jobs[0]
    assert snapshot.jobs[0].adopted
    assert snapshot.jobs[0].inputSnapshot == frozen
    assert len(snapshot.results) == 1
    assert snapshot.jobs[0].inputSnapshot.references[0].asset.assetId == asset.id
    assert snapshot.generationSpecs[-1] == spec.model_copy(update={
        'revision': spec.revision + 1, 'currentResultId': snapshot.results[0].id})
    assert not any(i.visible for i in snapshot.canvasItems)
    assert snapshot.references[0].active and snapshot.references[0].source.id == source.id
    assert (await runner.execute(command, session=session)) == receipt
    assert len(provider.calls) == 1
    await runner.close()
    reopened = CreationProjects(LocalProjects(store.local.repository)).snapshot(pid)
    assert reopened == snapshot
    assert len(reopened.canvasItems) == 2  # No per-request execution node.


@pytest.mark.anyio
@pytest.mark.parametrize('binding', ['follow_current', 'pinned'])
@pytest.mark.parametrize('hidden_by', ['source', 'group'])
async def test_hidden_reference_keeps_structured_prompt_and_real_frozen_input(project, binding, hidden_by):
    from opendirector.application.creation.creation_canvas import asset_ref, current_generation_inputs
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    try:
        source, asset = text_material(project, text='中文 source body')
        target, spec = configure(project, config)
        ref_id = uuid4()
        reference = dict(id=ref_id, projectId=pid, binding=binding, targetSpecId=spec.id,
            source=dict(id=source.id) if binding == 'follow_current' else asset_ref(asset))
        if binding == 'pinned': reference['sourceVersion'] = ver('canvas_item', source)
        assert send(store, pid, 'reference.add', session=session,
            versions=[ver('canvas_item', target), ver('generation_spec', spec)], reference=reference).status == 'applied'
        spec = store.snapshot(pid).generationSpecs[-1]
        assert send(store, pid, 'generationSpec.setPrompt', session=session,
            versions=[ver('generation_spec', spec)], specId=spec.id, prompt='Use @Source',
            promptContent=[dict(type='text', text='Use '), dict(type='reference', referenceId=ref_id)]).status == 'applied'
        hidden = source
        if hidden_by == 'group':
            parent_id = uuid4()
            assert send(store, pid, 'creation.batch', session=session,
                versions=[ver('canvas_item', source)], operations=[
                    dict(type='canvas.show', payload=dict(item=dict(id=parent_id, projectId=pid, kind='group'))),
                    dict(type='canvas.update', payload=dict(itemId=source.id, parentId=parent_id))]).status == 'applied'
            hidden = next(item for item in store.snapshot(pid).canvasItems if item.id == parent_id)
        assert send(store, pid, 'canvas.hide', session=session,
            versions=[ver('canvas_item', hidden)], itemId=hidden.id).status == 'applied'
        snapshot = store.snapshot(pid)
        spec = snapshot.generationSpecs[-1]
        effective, references = current_generation_inputs(snapshot, spec, None, visible=set())
        assert effective == spec and effective.promptContent[-1].referenceId == ref_id
        assert len(references) == 1 and references[0].asset.assetId == asset.id
        target = next(item for item in snapshot.canvasItems if item.id == target.id)
        provider.finish.set()
        command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
            payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
        assert (await runner.execute(command, session=session)).status == 'accepted'
        await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
        job = store.snapshot(pid).jobs[0]
        assert job.status == 'succeeded' and job.adopted
        assert job.inputSnapshot.spec.promptContent[-1].referenceId == ref_id
        assert job.inputSnapshot.references[0].asset.fingerprint == asset.fingerprint
        assert provider.calls[0]['referenceIds'] == [str(asset.id)]
        assert provider.calls[0]['promptContent'][-1]['assetId'] == str(asset.id)
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_changed_intent_retains_candidate_without_overwriting_edits(project):
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    target, spec = configure(project, config)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    assert (await runner.execute(command, session=session)).status == 'accepted'
    await asyncio.wait_for(provider.started.wait(), 3)
    current = store.snapshot(pid).generationSpecs[-1]
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', current)],
        spec=current.model_copy(update={'prompt': 'My newer edit'})).status == 'applied'
    provider.finish.set()
    await asyncio.gather(*(j.future for j in list(runner.jobs.values())))
    snapshot = store.snapshot(pid)
    assert snapshot.jobs[0].status == 'succeeded', snapshot.jobs[0]
    assert not snapshot.jobs[0].adopted
    assert snapshot.generationSpecs[-1].prompt == 'My newer edit'
    assert snapshot.generationSpecs[-1].currentResultId is None
    assert len(snapshot.results) == len(snapshot.assets) == 1
    await runner.close()


def test_plain_text_video_freezes_effective_mode_without_rewriting_intent(project):
    store, pid, session = project
    provider = Provider()
    runner, _ = runtime(project, provider)
    config = runner.configs.save('video', 'http://127.0.0.1:12345/v1', 'standard-video-fixture', '',
        connection_type='self_hosted', protocol='vllm_omni', auth_mode='none', video_adapter='standard',
        video_capabilities={'outputs': [{'resolution': '480P', 'width': 832, 'height': 480, 'durations': [5]}],
                            'defaultResolution': '480P', 'defaultDuration': 5, 'dimensionStep': 2})
    target, spec = media(project, 'video')
    spec = spec.model_copy(update={'prompt': 'A blue sky', 'modelConfigId': UUID(config['id']),
        'parameters': spec.parameters.model_copy(update={'videoMode': 'reference', 'resolution': '480P'})})
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)], spec=spec).status == 'applied'
    before = store.snapshot(pid)
    spec, target = before.generationSpecs[-1], before.canvasItems[-1]
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('generation_spec', spec), ver('canvas_item', target)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    receipt = runner.prepare(command, session=session)
    assert receipt.status == 'accepted', receipt
    after = store.snapshot(pid)
    assert after.generationSpecs[-1].parameters.videoMode == 'reference'
    job = after.jobs[-1]
    assert job.inputSnapshot.spec.parameters.videoMode == 'first_frame'
    assert runner.task(job)['videoMode'] == 'first_frame'
    assert job.execution.size == '832x480'
    assert job.execution.durationSeconds == 5
    assert runner.prepare(command, session=session) == receipt
    assert len(store.snapshot(pid).jobs) == 1


@pytest.mark.anyio
async def test_hiding_mentioned_source_during_generation_preserves_spec_and_adoption(project):
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    try:
        source, asset = text_material(project)
        target, spec = configure(project, config)
        ref_id = uuid4()
        assert send(store, pid, 'reference.add', session=session,
            versions=[ver('canvas_item', target), ver('generation_spec', spec)],
            reference=dict(id=ref_id, projectId=pid, binding='follow_current',
                source=dict(id=source.id), targetSpecId=spec.id)).status == 'applied'
        spec = store.snapshot(pid).generationSpecs[-1]
        assert send(store, pid, 'generationSpec.setPrompt', session=session,
            versions=[ver('generation_spec', spec)], specId=spec.id,
            prompt='Use ', promptContent=[dict(type='text', text='Use '),
                dict(type='reference', referenceId=ref_id)]).status == 'applied'
        spec = store.snapshot(pid).generationSpecs[-1]
        target = next(item for item in store.snapshot(pid).canvasItems if item.id == target.id)
        command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
            payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
        assert (await runner.execute(command, session=session)).status == 'accepted'
        await asyncio.wait_for(provider.started.wait(), 3)
        assert send(store, pid, 'canvas.hide', session=session,
            versions=[ver('canvas_item', source)], itemId=source.id).status == 'applied'
        provider.finish.set()
        await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
        snapshot = store.snapshot(pid)
        assert snapshot.jobs[0].status == 'succeeded'
        assert snapshot.jobs[0].adopted
        assert snapshot.jobs[0].inputSnapshot.references[0].asset.assetId == asset.id
        assert snapshot.generationSpecs[-1] == spec.model_copy(update={
            'revision': spec.revision + 1, 'currentResultId': snapshot.results[0].id})
        assert len(snapshot.results) == 1
        assert len(provider.calls) == 1
    finally:
        provider.finish.set()
        await runner.close()


@pytest.mark.anyio
async def test_accepted_job_resumes_while_another_change_is_publishing(project, monkeypatch):
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    target, spec = configure(project, config)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    with monkeypatch.context() as deferred:
        deferred.setattr(runner, '_launch', lambda *args: None)
        receipt = await runner.execute(command, session=session)
    assert receipt.status == 'accepted'
    target = store.snapshot(pid).canvasItems[0]
    journaled, release = Event(), Event()

    def pause(stage):
        if stage == 'journaled':
            journaled.set()
            assert release.wait(10)

    monkeypatch.setattr(store, '_checkpoint', pause)
    publication = asyncio.create_task(asyncio.to_thread(send, store, pid, 'canvas.hide',
        session=session, versions=[ver('canvas_item', target)], itemId=target.id))
    try:
        assert await asyncio.to_thread(journaled.wait, 5)
        recovered = await runner.recover(str(pid), str(receipt.jobIds[0]))
        assert recovered.id == receipt.jobIds[0]
        assert str(recovered.id) in runner.jobs
    finally:
        release.set()
        provider.finish.set()
        published = await publication
        try:
            await asyncio.wait_for(asyncio.gather(*(worker.future for worker in list(runner.jobs.values()))), 10)
        finally:
            await runner.close()
    assert published.status == 'applied'
    snapshot = store.snapshot(pid)
    assert not snapshot.canvasItems[0].visible
    assert snapshot.jobs[0].status == 'succeeded'
    assert snapshot.jobs[0].inputSnapshot.spec.id == spec.id
    assert len(provider.calls) == len(snapshot.results) == 1

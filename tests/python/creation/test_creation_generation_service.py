"""Provider doubles exercise the real durable runtime, files and restart path."""
from test_creation_canvas_service import make_project_case
import asyncio
import sys
from base64 import b64decode
from contextlib import asynccontextmanager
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
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.providers import GeneratedArtifact
from test_creation_canvas_service import image_material, project, media, send, text_material, ver


pytestmark = pytest.mark.cpu
HARNESS_PROOF = 'a' * 64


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


def configure(project, config, *, kind='text'):
    store, pid, session = project
    target, spec = media(project, kind=kind)
    changed = spec.model_copy(update={'prompt': 'Use the source', 'modelConfigId': UUID(config['id'])})
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)], spec=changed).status == 'applied'
    return target, store.snapshot(pid).generationSpecs[-1]


@pytest.mark.anyio
async def test_batch_accepts_original_draft_atomically_before_workers(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        await check_batch_accepts_original_draft_atomically_before_workers(project, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_execute_dispatches_prepared_batch_once_after_reopen(project)


async def check_batch_accepts_original_draft_atomically_before_workers(project, monkeypatch):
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


async def check_execute_dispatches_prepared_batch_once_after_reopen(project):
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
async def test_receipt_replay_does_not_dispatch_after_peer_records_failure(tmp_path_factory):
    for boundary in ['before_recover', 'before_claim']:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            project = make_project_case(tmp_path)
            await check_receipt_replay_does_not_dispatch_after_peer_records_failure(project, monkeypatch, boundary)


async def check_receipt_replay_does_not_dispatch_after_peer_records_failure(project, monkeypatch, boundary):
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
async def test_batch_dispatch_failure_returns_original_receipt_for_pending_cancel(tmp_path_factory):
    for checkpoint_fails in [False, True]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            project = make_project_case(tmp_path)
            await check_batch_dispatch_failure_returns_original_receipt_for_pending_cancel(project, monkeypatch, checkpoint_fails)


async def check_batch_dispatch_failure_returns_original_receipt_for_pending_cancel(project, monkeypatch, checkpoint_fails):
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
async def test_failed_dispatch_cannot_submit_from_a_new_runner(tmp_path_factory):
    for checkpoint_fails in [False, True]:
        for entry in ['replay', 'startup']:
            with pytest.MonkeyPatch.context() as monkeypatch:
                tmp_path = tmp_path_factory.mktemp('case')
                project = make_project_case(tmp_path)
                await check_failed_dispatch_cannot_submit_from_a_new_runner(project, monkeypatch, entry, checkpoint_fails)


async def check_failed_dispatch_cannot_submit_from_a_new_runner(project, monkeypatch, entry, checkpoint_fails):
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
async def test_candidate_batch_preserves_explicit_placement_policy(tmp_path_factory):
    for show in [False, True]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            project = make_project_case(tmp_path)
            await check_candidate_batch_preserves_explicit_placement_policy(project, monkeypatch, show)


async def check_candidate_batch_preserves_explicit_placement_policy(project, monkeypatch, show):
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
@pytest.mark.parametrize(('kind', 'capability'), [('text', 'agent'), ('image', 'image')])
@pytest.mark.parametrize('with_reference', [False, True])
async def test_enabled_harness_source_runs_in_the_durable_generation_job(
    project, monkeypatch, tmp_path, kind, capability, with_reference,
):
    from opendirector.agent import harness_generation, prompt_rewrite

    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    configs.save_harness_capabilities('codex', [capability])
    _, revision = configs.harness_for_verification('codex', capability)
    configs.mark_harness_verified('codex', capability, revision, HARNESS_PROOF, input_modalities=['text', 'image'])
    config, = configs.harness_sources()
    assert configs.list() == []
    target, spec = media(project, kind=kind)
    changed = spec.model_copy(update={'prompt': 'Generate this content', 'modelConfigId': UUID(config['id'])})
    if kind == 'text':
        changed = changed.model_copy(update={'parameters': spec.parameters.model_copy(update={'maxTokens': 1})})
    assert send(store, pid, 'generationSpec.update', session=session,
                versions=[ver('generation_spec', spec)], spec=changed).status == 'applied'
    spec = store.snapshot(pid).generationSpecs[-1]
    reference_id = None
    if with_reference:
        _, reference = image_material(project, 'Codex reference')
        reference_id = reference.id
        linked = send(store, pid, 'reference.add', session=session,
            versions=[ver('canvas_item', target), ver('generation_spec', spec)],
            reference=dict(id=uuid4(), projectId=pid, binding='pinned', source=asset_ref(reference), targetSpecId=spec.id))
        assert linked.status == 'applied', linked
        snapshot = store.snapshot(pid)
        target = next(item for item in snapshot.canvasItems if item.id == target.id)
        spec = next(item for item in snapshot.generationSpecs if item.id == spec.id)
    runner = CreationGeneration(store, configs)
    image = BytesIO()
    if with_reference:
        Image.new('RGB', (32, 32), 'blue').save(image, 'WEBP', save_all=True,
            append_images=[Image.new('RGB', (32, 32), 'red')], duration=100)
    else:
        Image.new('RGB', (32, 32), 'blue').save(image, 'JPEG')
    expected = (GeneratedArtifact('md', b'Generated by the test Harness') if kind == 'text'
                else GeneratedArtifact('webp' if with_reference else 'jpg', image.getvalue()))

    async def environment(runtime):
        assert runtime == 'codex'
        return {'harnessModelId': 'fixture-vision', 'inputModalities': ['text', 'image'],
                'verificationFingerprint': HARNESS_PROOF}

    from opendirector.application.creation.creation_canvas import CreationCanvas

    assert CreationCanvas(store).projection(pid)['capabilities'][str(target.id)].canGenerate

    async def rewrite(source, model, thinking, messages, *, before_dispatch, on_model=None, timeout=None):
        await before_dispatch()
        assert (source, model) == ('codex', 'fixture-vision')
        assert 'approximately 1 token' in messages[0]['content']
        assert not with_reference and messages[1]['content'] == 'Generate this content'
        return expected.data.decode()

    async def codex_image(parts, model, *, before_dispatch):
        await before_dispatch(reported_model='fixture-vision' if with_reference else 'fixture-session')
        assert model == 'fixture-vision'
        turn_items = harness_generation._codex_turn_input(parts, tmp_path)
        assert turn_items[0]['text'] == 'Generate this content'
        images = [part for part in turn_items if part['type'] == 'localImage']
        assert len(images) == int(with_reference)
        if images:
            with Image.open(images[0]['path']) as attachment:
                assert attachment.getpixel((8, 8)) == (0, 0, 255)
        return expected

    async def codex_turn(parts, model, *, kind, instructions, thinking, before_dispatch):
        assert kind == 'text' and with_reference
        assert 'approximately 1 token' in instructions
        return (await codex_image(parts, model, before_dispatch=before_dispatch)).data.decode()

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(prompt_rewrite, 'rewrite', rewrite)
    monkeypatch.setattr(harness_generation, 'codex_image', codex_image)
    monkeypatch.setattr(harness_generation, '_codex_turn', codex_turn)
    try:
        submit = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
            payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
        turn = uuid4()
        via_assistant = kind == 'image' or with_reference
        if via_assistant:
            from opendirector.agent.tools import AgentTools

            assistant = AgentTools(store, runner, configs)
            model_catalog = await assistant.execute(pid, turn, session, 'catalog', 'read_project', {}, [], None, 'codex')
            assert config['id'] in {entry['id'] for entry in model_catalog['models']}
            other = await assistant.execute(pid, turn, session, 'catalog-claude', 'read_project', {}, [], None, 'claude')
            assert config['id'] not in {entry['id'] for entry in other['models']}
            arguments = submit.model_dump(mode='json', exclude={'commandId', 'projectId'})
            receipt = await assistant.execute(pid, turn, session, 'submit', 'execute_command', arguments, [], None, 'codex')
            assert receipt['status'] == 'accepted', receipt
        else:
            receipt = await asyncio.to_thread(runner.prepare, submit, session=session)
            assert receipt.status == 'accepted', receipt
            await runner.recover(pid, receipt.jobIds[0])
        await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
        snapshot = store.snapshot(pid)
        job, = snapshot.jobs
        assert job.status == 'succeeded' and job.adopted, job
        assert job.agentRunId == (turn if via_assistant else None)
        assert job.inputSnapshot.model.protocol == 'harness_cli'
        assert job.inputSnapshot.model.harnessModelId == 'fixture-vision'
        if kind == 'text':
            assert job.harnessExecutionModelId == ('fixture-vision' if with_reference else None)
        else:
            assert job.harnessExecutionModelId == ('fixture-vision' if with_reference else 'fixture-session')
        if kind == 'image':
            assert job.adapterParameters == {}
            assert job.execution.size == 'auto'
            assert job.execution.outputFormat == 'auto'
            assert job.execution.responseFormat is None
        else:
            assert job.execution.maxTokens == 1
            assert job.execution.lengthMode == 'prompt_target'
        assert job.inputSnapshot.model.harnessModelId == 'fixture-vision'
        assert job.inputSnapshot.model.harnessVerificationFingerprint == runner._job_fingerprint(
            {'verificationFingerprint': HARNESS_PROOF, 'capabilityRevision': revision})
        assert job.inputSnapshot.model.inputModalities == ('text', 'image')
        assert [ref.asset.assetId for ref in job.inputSnapshot.references] == ([reference_id] if with_reference else [])
        stream, asset = runner.assets.open_media(pid, job.asset.assetId)
        with stream:
            assert stream.read() == expected.data
        assert asset.kind == kind and asset.provenance.jobId == job.id
        configs.save_harness_capabilities('codex', [])
        assert configs.harness_sources() == []
        assert store.snapshot(pid).jobs[0].asset == job.asset
    finally:
        await runner.close()


def test_verified_image_input_is_saved_per_capability_and_cleared_on_disable(tmp_path):
    configs = ModelConfigs(tmp_path)
    configs.save_harness_capabilities('codex', ['agent', 'image'])
    for kind, inputs in [('agent', ['text', 'image']), ('image', ['text'])]:
        _, revision = configs.harness_for_verification('codex', kind)
        configs.mark_harness_verified('codex', kind, revision, HARNESS_PROOF, input_modalities=inputs)

    def reopened():
        return {item['kind']: item['inputModalities'] for item in ModelConfigs(tmp_path).harness_sources()}

    assert reopened() == {'agent': ['text', 'image'], 'image': ['text']}
    _, revision = configs.harness_for_verification('codex', 'image', force=True)
    assert reopened() == {'agent': ['text', 'image']}
    configs.mark_harness_verified('codex', 'image', revision, HARNESS_PROOF, input_modalities=['text', 'image'])
    assert reopened()['image'] == ['text', 'image']
    configs.save_harness_capabilities('codex', ['image'])
    configs.save_harness_capabilities('codex', ['agent', 'image'])
    assert reopened() == {'image': ['text', 'image']}
    _, revision = configs.harness_for_verification('codex', 'agent')
    configs.mark_harness_verified('codex', 'agent', revision, HARNESS_PROOF, input_modalities=['text'])
    assert reopened()['agent'] == ['text']


def verified_harness_request(project, kind='text', *, reference=None, engine='codex'):
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    capability = 'agent' if kind == 'text' else kind
    configs.save_harness_capabilities(engine, [capability])
    _, revision = configs.harness_for_verification(engine, capability)
    configs.mark_harness_verified(engine, capability, revision, HARNESS_PROOF,
        input_modalities=['text', 'image'] if reference is not None else ())
    target, spec = configure(project, configs.harness_sources()[0], kind=kind)
    if reference is not None:
        linked = send(store, pid, 'reference.add', session=session,
            versions=[ver('canvas_item', target), ver('generation_spec', spec)],
            reference=dict(id=uuid4(), projectId=pid, binding='pinned', source=asset_ref(reference), targetSpecId=spec.id))
        assert linked.status == 'applied'
        snapshot = store.snapshot(pid)
        target, spec = snapshot.canvasItems[-1], snapshot.generationSpecs[-1]
    submit = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    return configs, submit


@pytest.mark.parametrize('kind', ['image', 'text'])
@pytest.mark.parametrize('supports_images', [False, True])
def test_harness_reference_rules_follow_current_default(project, monkeypatch, kind, supports_images):
    from opendirector.agent import harness_generation
    from opendirector.application.creation.creation_canvas import CreationCanvas

    store, pid, session = project
    _, reference = image_material(project, 'Reference')
    configs, submit = verified_harness_request(project, kind, reference=reference)
    if supports_images:
        capability = 'agent' if kind == 'text' else kind
        _, revision = configs.harness_for_verification('codex', capability, force=True)
        configs.mark_harness_verified('codex', capability, revision, HARNESS_PROOF, input_modalities=['text'])

    async def environment(runtime):
        return {'harnessModelId': 'new-default', 'inputModalities': ['text', 'image'] if supports_images else ['text'],
                'verificationFingerprint': HARNESS_PROOF}

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    runner = CreationGeneration(store, configs)
    canvas = CreationCanvas(store)
    catalog = canvas.model_catalog(None, 'codex')
    view = canvas.projection(pid, active_harness='codex')
    check = runner.precheck(store.snapshot(pid), (submit.payload.specId,), active_harness='codex')
    receipt = runner.prepare(submit, session=session, active_harness='codex')
    assert ('image' in catalog[0]['inputRules']['allowedKinds']) is supports_images
    assert view['capabilities'][str(submit.payload.originItemId)].canGenerate is supports_images
    assert check['allReady'] is supports_images
    assert (receipt.status == 'accepted') is supports_images
    assert len(store.snapshot(pid).jobs) == int(supports_images)


@pytest.mark.parametrize('kind', ['image', 'text'])
def test_canvas_projection_uses_saved_capabilities_when_harness_header_is_absent(project, monkeypatch, kind):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from opendirector.agent import harness_generation
    from opendirector_api.creation import creation_routes

    store, pid, _ = project
    _, reference = image_material(project, 'Reference')
    _, submit = verified_harness_request(project, kind, reference=reference)
    observed = {'harnessModelId': 'fixture', 'inputModalities': ['text', 'image'], 'verificationFingerprint': HARNESS_PROOF}
    probes = []

    async def environment(runtime):
        probes.append(runtime)
        return observed

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    app = FastAPI()
    app.include_router(creation_routes(store))
    with TestClient(app) as client:
        for runtime, proof, expected in [
            (None, 'b' * 64, True),
            ('default', HARNESS_PROOF, False),
            ('claude', HARNESS_PROOF, False),
            ('codex', HARNESS_PROOF, True),
            ('codex', 'b' * 64, False),
        ]:
            observed['verificationFingerprint'] = proof
            headers = {'X-OpenDirector-Harness': runtime} if runtime is not None else {}
            response = client.get(f'/api/creation/projects/{pid}/canvas', headers=headers).raise_for_status()
            capabilities = response.json()['capabilities'][str(submit.payload.originItemId)]
            assert capabilities['canGenerate'] is expected
            assert capabilities['canAcceptReferences'] is expected
    assert probes == ['codex', 'codex']


@pytest.mark.anyio
async def test_assistant_summary_shares_the_active_model_catalog(project, monkeypatch, tmp_path):
    from opendirector.agent import harness_generation
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools

    async def environment(runtime):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': HARNESS_PROOF}

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    store, pid, session = project
    configs, _ = verified_harness_request(project, 'image')
    standard = configs.save('agent', 'http://models.test/v1', 'ordinary-text', '', auth_mode='none')
    runner = CreationGeneration(store, configs)
    run = RunContext(runtime='codex', project_id=pid, turn_id=uuid4(), session=session, directory=tmp_path,
                     config=None, messages=[], selected_skills=[])
    gateway = ToolGateway(AgentTools(store, runner, configs), run)
    try:
        read = await gateway.call('catalog', 'read_project', {'view': 'summary'})
        query = await gateway.call('summary', 'query', {'type': 'project.get', 'view': 'summary'})
        models = read.value['project']['models']
        assert [m['id'] for m in models] == [m['id'] for m in read.value['models']] == [
            standard['id'], configs.harness_sources()[0]['id']]
        assert models == query.value['models']
    finally:
        await gateway.close()
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('kind', ['image', 'text'])
@pytest.mark.parametrize('runtime', ['claude', 'default'])
async def test_assistant_cannot_submit_a_node_outside_its_harness_catalog(project, monkeypatch, tmp_path, kind, runtime):
    from opendirector.agent import harness_generation
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools

    store, pid, session = project
    configs, submit = verified_harness_request(project, kind=kind)
    spec, = store.snapshot(pid).generationSpecs
    probes = []

    async def environment(name):
        probes.append(name)
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': HARNESS_PROOF}

    async def generate(*args, **kwargs):
        pytest.fail('An inactive Harness must not receive a request')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    runner = CreationGeneration(store, configs)
    run = RunContext(runtime=runtime, project_id=pid, turn_id=uuid4(), session=session, directory=tmp_path,
                     config=None, messages=[], selected_skills=[])
    gateway = ToolGateway(AgentTools(store, runner, configs), run)
    try:
        project_read = await gateway.call('catalog', 'read_project', {})
        assert not project_read.error and project_read.value['models'] == []
        assert configs.harness_catalog(runtime=runtime)['models'] == []
        checked = await gateway.call('check', 'query', {'type': 'generation.precheck', 'specIds': [str(spec.id)]})
        assert not checked.error and not checked.value['allReady'] and checked.value['items'][0]['issues']
        arguments = submit.model_dump(mode='json', exclude={'commandId', 'projectId'})
        response = await gateway.call('submit', 'execute_command', arguments)
        assert response.error, response.value
        schema = await gateway.call('schema', 'command_schema', {
            'type': 'generationSpec.update', 'modelConfigId': str(spec.modelConfigId)})
        assert schema.error
        reopened = CreationProjects(LocalProjects(store.local.repository)).snapshot(pid)
        assert not probes and not reopened.jobs and not reopened.results
        assert reopened.generationSpecs[0] == spec
    finally:
        await gateway.close()
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('change', ['none', 'account', 'switch_back', 'model', 'inputs', 'disabled', 'reverifying', 'reenabled',
                                    'login_expired', 'catalog_timeout', 'catalog_unavailable', 'catalog_admission_timeout'])
async def test_harness_dispatch_rechecks_verification_after_waiting_for_a_slot(project, monkeypatch, change):
    from opendirector.agent import harness_generation
    from opendirector.application.creation import generation_runtime

    store, pid, session = project
    configs, submit = verified_harness_request(project)
    observed = {'harnessModelId': 'same-cli-model', 'inputModalities': ['text'], 'verificationFingerprint': HARNESS_PROOF}
    sent = []
    probe_timeouts = 2 if change == 'catalog_admission_timeout' else 0
    slot = generation_runtime.provider_slot
    original_environment = harness_generation.generation_environment

    @asynccontextmanager
    async def acquire(*args, **kwargs):
        nonlocal probe_timeouts
        async with slot(*args, **kwargs):
            assert store.snapshot(pid).jobs[0].phase == 'queued'
            if change == 'account':
                observed['verificationFingerprint'] = 'b' * 64
            elif change == 'switch_back':
                for proof in ('b' * 64, HARNESS_PROOF):
                    _, revision = configs.harness_for_verification('codex', 'agent', fingerprint=proof)
                    configs.mark_harness_verified('codex', 'agent', revision, proof)
            elif change == 'model':
                observed['harnessModelId'] = 'different-cli-model'
            elif change == 'inputs':
                observed['inputModalities'] = ['text', 'image']
            elif change == 'disabled':
                configs.save_harness_capabilities('codex', [])
            elif change == 'reenabled':
                configs.save_harness_capabilities('codex', [])
                configs.save_harness_capabilities('codex', ['agent'])
                _, revision = configs.harness_for_verification('codex', 'agent')
                configs.mark_harness_verified('codex', 'agent', revision, HARNESS_PROOF)
            elif change == 'reverifying':
                configs.harness_for_verification('codex', 'agent', force=True)
            elif change == 'login_expired':
                from opendirector.agent import runtime

                async def expired(_runtime):
                    return 'needs_login'

                with monkeypatch.context() as patch:
                    patch.setattr(runtime, 'runtime_readiness', expired)
                    patch.setattr(harness_generation, 'generation_environment', original_environment)
                    assert await harness_generation.checked_generation_environment(configs, 'codex', observe=True) == {}
                reopened = ModelConfigs(store.local.repository)
                assert not reopened.harness_sources()
                _, revision = reopened.harness_for_verification('codex', 'agent', fingerprint=HARNESS_PROOF)
                reopened.mark_harness_verified('codex', 'agent', revision, HARNESS_PROOF)
            elif change in {'catalog_timeout', 'catalog_unavailable'}:
                probe_timeouts = 1 if change == 'catalog_timeout' else 2
            yield

    async def environment(runtime):
        nonlocal probe_timeouts
        if probe_timeouts:
            probe_timeouts -= 1
            raise ProjectError('读取 CLI 模型列表失败，请重试或检查 CLI 配置。', 503) from TimeoutError()
        return observed.copy()

    async def generate(source, prompt, **kwargs):
        await kwargs['before_dispatch']()
        sent.append(source['harnessModelId'])
        return GeneratedArtifact('md', b'Original screenplay')

    monkeypatch.setattr(generation_runtime, 'provider_slot', acquire)
    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    runner = CreationGeneration(store, configs)
    try:
        receipt = await runner.execute(submit, session=session)
        if change == 'catalog_admission_timeout':
            from opendirector_api.localization import localized_error_for_language, localized_pipeline_issue

            assert receipt.status == 'rejected' and not receipt.jobIds and not sent
            issue, = receipt.issues
            assert issue.code == 'harness_catalog_timeout'
            translated = issue.model_dump()
            pipeline_english = localized_pipeline_issue('en-US', translated)
            pipeline_chinese = localized_pipeline_issue('zh-CN', translated)
            for locale, expected in [('en-US', 'No generation request was sent'), ('zh-CN', '未提交生成请求')]:
                assert expected in localized_error_for_language(locale, chinese=issue.message, status=422, code=issue.code)
                assert expected in pipeline_english['localizedMessages'][locale]
                assert expected in pipeline_chinese['localizedMessages'][locale]
            assert pipeline_english['message'] == pipeline_english['localizedMessages']['en-US']
            assert pipeline_chinese['message'] == pipeline_chinese['localizedMessages']['zh-CN']
            return
        assert receipt.status == 'accepted', receipt
        job = await runner.wait_for_job(pid, receipt.jobIds[0])
        if change in {'none', 'model', 'inputs', 'catalog_timeout'}:
            assert sent == [observed['harnessModelId']] and job.status == 'succeeded' and job.adopted
            assert job.inputSnapshot.model.harnessModelId == 'same-cli-model'
            assert job.harnessExecutionModelId is None
        else:
            assert not sent and job.status == 'failed' and job.asset is None
            expected_error = 'harness_catalog_timeout' if change == 'catalog_unavailable' else 'harness_settings_changed'
            assert job.errorDetails.providerCode == expected_error
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('selected_model', [None, 'selected-model'])
async def test_assistant_command_schema_uses_current_harness_model(project, monkeypatch, tmp_path, selected_model):
    from opendirector.agent import harness_generation
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools

    store, pid, session = project
    configs, submit = verified_harness_request(project, kind='image')
    source, = configs.harness_sources(runtime='codex')
    probes = []

    async def environment(runtime, *, model_id=None):
        probes.append((runtime, model_id))
        if model_id != selected_model:
            raise ProjectError('Fixture model is unavailable.', 409, code='harness_model_unavailable')
        return {'harnessModelId': model_id or 'fixture-default', 'inputModalities': ['text', 'image'],
                'verificationFingerprint': HARNESS_PROOF, 'imageVerificationFingerprint': HARNESS_PROOF}

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    runner = CreationGeneration(store, configs)
    context = RunContext(runtime='codex', project_id=pid, turn_id=uuid4(), session=session, directory=tmp_path,
                         config=None, messages=[], selected_skills=[], runtime_model=selected_model)
    gateway = ToolGateway(AgentTools(store, runner, configs), context)
    try:
        precheck = await gateway.call('precheck', 'query', {
            'type': 'generation.precheck', 'specIds': [str(submit.payload.specId)],
        })
        assert not precheck.error and precheck.value['allReady'], precheck.value
        result = await gateway.call('schema', 'command_schema', {
            'type': 'generationSpec.update', 'modelConfigId': str(source['id']),
        })
        assert not result.error, result.value
        assert probes == [('codex', selected_model), ('codex', selected_model)]
        assert not store.snapshot(pid).jobs
    finally:
        await gateway.close()
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('entry', ['canvas', 'assistant', 'restart'])
@pytest.mark.parametrize('available', [True, False])
@pytest.mark.parametrize('engine', ['codex', 'claude'])
async def test_explicit_assistant_model_survives_queueing(project, monkeypatch, tmp_path, entry, available, engine):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from opendirector_api.creation import creation_routes

    from opendirector.agent import catalog, harness_generation, runtime
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools
    from opendirector.application.creation import generation_runtime

    store, pid, session = project
    configs, request = verified_harness_request(project, engine=engine)
    sent = []
    checks = []
    queued = False
    slot = generation_runtime.provider_slot

    @asynccontextmanager
    async def acquire(*args, **kwargs):
        nonlocal queued
        async with slot(*args, **kwargs):
            queued = True
            yield

    async def readiness(runtime_name, **kwargs):
        assert runtime_name == engine
        return 'ready'

    async def choices(runtime_name, *, verification_context=None):
        assert runtime_name == engine
        default = 'new-default' if queued else 'old-default'
        options = [dict(id=default, isDefault=True, inputModalities=['text'])]
        if available or not queued:
            options.append(dict(id='selected-model', isDefault=False, inputModalities=['text', 'image']))
        return options

    async def environment(engine, *, model_id=None):
        checks.append(model_id)
        value = await real_environment(engine, model_id=model_id)
        value['verificationFingerprint'] = HARNESS_PROOF
        return value

    async def generate(source, prompt, *, before_dispatch, **kwargs):
        await before_dispatch()
        sent.append(source['harnessModelId'])
        return GeneratedArtifact('md', b'Script from the selected model')

    real_environment = harness_generation.generation_environment
    monkeypatch.setattr(runtime, 'runtime_readiness', readiness)
    monkeypatch.setattr(catalog, 'model_choices', choices)
    monkeypatch.setattr(harness_generation.prompt_rewrite, 'cli_args', lambda _: [sys.executable])
    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    monkeypatch.setattr(generation_runtime, 'provider_slot', acquire)
    runner = CreationGeneration(store, configs)
    try:
        if entry != 'assistant':
            body = request.model_dump(mode='json')
            body['payload']['harnessModelId'] = 'selected-model'
            if entry == 'restart':
                receipt = await asyncio.to_thread(runner.prepare, parse_command(body),
                                                  session=session, active_harness=engine)
                accepted, job_id = receipt.status, receipt.jobIds[0]
                await runner.close()
                reopened = CreationProjects(LocalProjects(store.local.repository))
                runner = CreationGeneration(reopened, ModelConfigs(reopened.local.repository))
                await runner.start()
            else:
                app = FastAPI()
                app.include_router(creation_routes(store, runner))
                async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver') as client:
                    headers = {'X-OpenDirector-Session': session, 'X-OpenDirector-Harness': engine,
                               'X-OpenDirector-Harness-Model': 'selected-model'}
                    precheck = await client.post(f'/api/creation/projects/{pid}/queries', headers=headers, json={
                        'type': 'generation.precheck', 'projectId': str(pid), 'queryId': str(uuid4()),
                        'specIds': [body['payload']['specId']],
                    })
                    assert precheck.raise_for_status().json()['allReady']
                    response = await client.post(f'/api/creation/projects/{pid}/commands', headers=headers, json=body)
                    receipt = response.raise_for_status().json()
                accepted, job_id = receipt['status'], UUID(receipt['jobIds'][0])
        else:
            context = RunContext(runtime=engine, project_id=pid, turn_id=uuid4(), session=session,
                directory=tmp_path, config=None, messages=[], selected_skills=[], runtime_model='selected-model')
            gateway = ToolGateway(AgentTools(store, runner, configs), context)
            try:
                precheck = await gateway.call('precheck', 'query', {
                    'type': 'generation.precheck', 'specIds': [str(request.payload.specId)],
                })
                assert not precheck.error and precheck.value['allReady'], precheck.value
                response = await gateway.call('submit', 'execute_command',
                    request.model_dump(mode='json', exclude={'projectId', 'commandId'}))
                assert not response.error, response.value
                accepted, job_id = response.value['status'], UUID(response.value['jobIds'][0])
            finally:
                await gateway.close()
        assert accepted == 'accepted'
        job = await runner.wait_for_job(pid, job_id)
        assert job.inputSnapshot.model.harnessModelId == 'selected-model'
        assert job.inputSnapshot.model.harnessModelExplicit
        assert job.inputSnapshot.model.inputModalities == (('text', 'image') if engine == 'codex' else ('text',))
        assert checks and set(checks) == {'selected-model'}
        if available:
            assert job.status == 'succeeded' and job.adopted
            assert sent == ['selected-model'] and job.harnessExecutionModelId is None
        else:
            assert not sent and job.asset is None and not job.adopted
            assert job.errorDetails.providerCode == 'harness_model_unavailable'
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('failure,renew', [('harness_authentication', False), ('harness_authentication', True),
                                           ('harness_quota', False)])
async def test_cli_failure_only_revokes_matching_login_revisions(project, monkeypatch, failure, renew):
    from opendirector.agent import harness_generation

    store, pid, session = project
    configs, submit = verified_harness_request(project)
    configs.save_harness_capabilities('codex', ['agent', 'image'])
    _, revision = configs.harness_for_verification('codex', 'image')
    configs.mark_harness_verified('codex', 'image', revision, HARNESS_PROOF)

    async def environment(runtime):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': HARNESS_PROOF}

    async def generate(source, prompt, **kwargs):
        await kwargs['before_dispatch']()
        if renew:
            _, fresh = configs.harness_for_verification('codex', 'image', force=True)
            configs.mark_harness_verified('codex', 'image', fresh, HARNESS_PROOF)
        raise harness_generation._generation_error(failure, terminal=True)

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    runner = CreationGeneration(store, configs)
    try:
        receipt = await runner.execute(submit, session=session)
        job = await runner.wait_for_job(pid, receipt.jobIds[0])
        assert job.status == 'failed' and job.errorDetails.providerCode == failure
        remaining = {item['kind'] for item in ModelConfigs(store.local.repository).harness_sources()}
        expected = {'image'} if renew else set()
        assert remaining == ({'agent', 'image'} if failure == 'harness_quota' else expected)
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('engine', ['codex', 'claude'])
async def test_rejected_text_turn_revokes_queued_work_before_cli_exit(project, monkeypatch, tmp_path, engine):
    from opendirector.agent import harness_generation as harness

    store, pid, session = project
    configs, queued = verified_harness_request(project, engine=engine)
    target, spec = configure(project, configs.harness_sources()[0])
    request = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    event = ('{"type":"turn.failed","error":{"codexErrorInfo":"unauthorized"}}' if engine == 'codex'
             else '{"type":"assistant","error":"authentication_failed"}')
    script = tmp_path / 'login.py'
    marker = tmp_path / 'requests'
    script.write_text(f"""import sys, time
from pathlib import Path
sys.stdin.read()
with Path({str(marker)!r}).open('a') as f:
    f.write('sent')
print({event!r}, flush=True)
time.sleep(30)
""", encoding='utf-8')

    async def environment(runtime):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': HARNESS_PROOF}

    monkeypatch.setattr(harness, 'generation_environment', environment)
    monkeypatch.setattr(harness, 'HARNESS_TURN_TIMEOUT_SECONDS', 2)
    monkeypatch.setattr(harness.prompt_rewrite, 'cli_args', lambda _: [sys.executable, str(script)])
    monkeypatch.setattr(harness.native, 'codex_isolation_flags', lambda _: [])
    runner = CreationGeneration(store, configs)
    try:
        waiting = await asyncio.to_thread(runner.prepare, queued, session=session, active_harness=engine)
        receipt = await runner.execute(request, session=session, active_harness=engine)
        failed = await runner.wait_for_job(pid, receipt.jobIds[0])
        assert failed.errorDetails.providerCode == 'harness_authentication'
        assert not configs.harness_sources()
    finally:
        await runner.close()
    reopened = CreationProjects(LocalProjects(store.local.repository))
    runner = CreationGeneration(reopened, ModelConfigs(reopened.local.repository))
    try:
        await runner.start()
        job = await runner.wait_for_job(pid, waiting.jobIds[0])
        assert job.status == 'failed' and marker.read_text() == 'sent'
    finally:
        await runner.close()


async def cancel_from_peer(project, peer):
    store, pid, session = project
    job, = store.snapshot(pid).jobs
    assert job.phase == 'submit'
    cancel = parse_command(dict(commandId=uuid4(), projectId=pid, type='job.cancel',
        expectedVersions=[ver('job', job)], payload=dict(jobId=job.id)))
    assert (await peer.execute(cancel, session=session)).status == 'applied'
    assert store.snapshot(pid).jobs[0].status == 'cancelled'
    return job


@pytest.mark.anyio
@pytest.mark.parametrize('stage', ['text', 'image', 'stdin'])
@pytest.mark.parametrize('change', ['cancel', 'account', 'disabled', 'reenabled'])
async def test_harness_initialization_stops_first_request(project, monkeypatch, tmp_path, stage, change):
    from opendirector.agent import harness_generation

    kind = 'text' if stage == 'stdin' else stage
    store, pid, session = project
    reference = image_material(project, 'Reference')[1] if stage == 'text' else None
    configs, submit = verified_harness_request(project, kind=kind, reference=reference)
    runner = CreationGeneration(store, configs)
    peer = CreationGeneration(CreationProjects(store.local), configs)
    script = tmp_path / 'codex.py'
    script.write_text("""
import json, sys, time
from pathlib import Path

def pause():
    Path(__file__).with_suffix('.ready').touch()
    for _ in range(500):
        if Path(__file__).with_suffix('.go').exists():
            return
        time.sleep(.02)
    sys.exit(1)

if '--help' in sys.argv:
    sys.exit(0)
elif sys.argv[1] == 'exec':
    if '--image' in sys.argv:
        Path(__file__).with_suffix('.received').touch()
        pause()
    if sys.stdin.read():
        Path(__file__).with_suffix('.sent').touch()
else:
    assert not list(Path.cwd().glob('reference-*'))
    for line in sys.stdin:
        request = json.loads(line)
        if request['method'] == 'initialized':
            continue
        if request['method'] == 'turn/start':
            Path(__file__).with_suffix('.sent').touch()
            break
        if request['method'] == 'thread/start':
            pause()
        print(json.dumps(dict(id=request['id'], result=dict(thread=dict(id='test')))), flush=True)
""")

    identity = HARNESS_PROOF

    async def environment(runtime):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text', 'image'], 'verificationFingerprint': identity}

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation.prompt_rewrite, 'cli_args', lambda _: [sys.executable, str(script)])
    if stage == 'stdin':
        spawn = asyncio.create_subprocess_exec

        async def pause_after_spawn(*args, **kwargs):
            process = await spawn(*args, **kwargs)
            if str(script) in args:
                script.with_suffix('.ready').touch()
                async with asyncio.timeout(8):
                    while not script.with_suffix('.go').exists():
                        await asyncio.sleep(.02)
            return process

        monkeypatch.setattr(harness_generation.native, 'codex_isolation_flags', lambda _: [])
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', pause_after_spawn)
    try:
        receipt = await runner.execute(submit, session=session)
        assert receipt.status == 'accepted'
        async with asyncio.timeout(8):
            while not script.with_suffix('.ready').exists():
                await asyncio.sleep(.02)
        if change == 'cancel':
            await cancel_from_peer(project, peer)
        elif change == 'account':
            identity = 'b' * 64
        else:
            other = ModelConfigs(store.local.repository)
            other.save_harness_capabilities('codex', [])
            if change == 'reenabled':
                capability = 'agent' if kind == 'text' else kind
                other.save_harness_capabilities('codex', [capability])
                _, revision = other.harness_for_verification('codex', capability)
                other.mark_harness_verified('codex', capability, revision, HARNESS_PROOF)
        script.with_suffix('.go').touch()
        final = await runner.wait_for_job(pid, receipt.jobIds[0])
        assert not script.with_suffix('.sent').exists()
        assert not script.with_suffix('.received').exists()
        if change == 'cancel':
            assert final.status == 'cancelled' and final.cancelRequested and not final.resumeAllowed
        else:
            assert final.status == 'failed' and final.errorDetails.providerCode == 'harness_settings_changed'
        assert not final.asset and not store.snapshot(pid).results
    finally:
        script.with_suffix('.go').touch()
        await peer.close()
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('source', ['ui', 'agent'])
@pytest.mark.parametrize('sent', [False, True], ids=['before-dispatch', 'after-dispatch'])
async def test_local_harness_cancel_preserves_the_dispatch_outcome(project, monkeypatch, source, sent):
    from opendirector.agent import harness_generation

    store, pid, session = project
    configs, request = verified_harness_request(project)
    runner = CreationGeneration(store, configs)
    paused = asyncio.Event()
    calls = []
    turn = uuid4()
    hold = True

    async def environment(runtime, *, model_id=None):
        return dict(harnessModelId='fixture', inputModalities=['text'], verificationFingerprint=HARNESS_PROOF)

    async def generate(config, prompt, *, before_dispatch, **kwargs):
        if hold and not sent:
            paused.set()
            await asyncio.Future()
        await before_dispatch()
        calls.append(prompt)
        if hold:
            paused.set()
            await asyncio.Future()
        return GeneratedArtifact('md', b'Text from the new attempt.')

    async def submit(command):
        origin = (turn, str(command.commandId)) if source == 'agent' else None
        return await runner.execute(command, session=session, source=source, agent_origin=origin, active_harness='codex')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    try:
        original = await submit(request)
        assert original.status == 'accepted'
        await asyncio.wait_for(paused.wait(), 5)
        job = runner.get_job(pid, original.jobIds[0])
        cancel = parse_command(dict(type='job.cancel', projectId=pid, commandId=uuid4(),
            expectedVersions=[ver('job', job)], payload=dict(jobId=job.id)))
        assert (await runner.execute(cancel, session=session, source=source)).status == 'applied'
        cancelled = runner.get_job(pid, job.id)
        assert cancelled.status == 'cancelled' and cancelled.cancelRequested and not cancelled.resumeAllowed
        assert len(calls) == int(sent)
        assert cancelled.harness_submission_unconfirmed == sent
        assert cancelled.phase == ('submit' if sent else 'queued')

        recover = parse_command(dict(type='job.recover', projectId=pid, commandId=uuid4(),
            expectedVersions=[ver('job', cancelled)], payload=dict(jobId=job.id)))
        await runner.execute(recover, session=session, source=source)
        assert await submit(request) == original
        assert len(calls) == int(sent)

        hold = False
        snapshot = store.snapshot(pid)
        item = next(row for row in snapshot.canvasItems if row.id == request.payload.originItemId)
        spec = next(row for row in snapshot.generationSpecs if row.id == request.payload.specId)
        retry = parse_command(dict(type='generation.submit', projectId=pid, commandId=uuid4(),
            expectedVersions=[ver('canvas_item', item), ver('generation_spec', spec)],
            payload=dict(specId=spec.id, originItemId=item.id, expectedSpecRevision=spec.revision,
                         previousJobId=job.id)))
        receipt = await submit(retry)
        if sent:
            assert receipt.status == 'rejected' and receipt.issues[0].code == 'generation_submission_unknown'
        else:
            assert receipt.status == 'accepted', receipt.issues
            completed = await runner.wait_for_job(pid, receipt.jobIds[0])
            assert completed.status == 'succeeded' and completed.adopted and completed.previousJobId == job.id
        assert len(calls) == 1
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_capability_revoked_during_last_job_read_stops_dispatch(project, monkeypatch):
    from opendirector.agent import harness_generation

    store, pid, session = project
    configs, submit = verified_harness_request(project)
    runner = CreationGeneration(store, configs)
    sent = []

    async def environment(runtime):
        return dict(harnessModelId='fixture', inputModalities=['text'], verificationFingerprint=HARNESS_PROOF)

    async def generate(source, prompt, *, before_dispatch, **kwargs):
        read = runner.get_job

        def revoke(*args):
            job = read(*args)
            configs.save_harness_capabilities('codex', [])
            return job

        with monkeypatch.context() as patch:
            patch.setattr(runner, 'get_job', revoke)
            await before_dispatch()
        sent.append(prompt)
        return GeneratedArtifact('md', b'Unexpected dispatch')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    try:
        receipt = await runner.execute(submit, session=session)
        final = await runner.wait_for_job(pid, receipt.jobIds[0])
        assert final.status == 'failed' and final.errorDetails.providerCode == 'harness_settings_changed'
        assert not sent and not store.snapshot(pid).results
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('kind,changed', [('text', False), ('image', False), ('image', True)])
async def test_peer_cancel_during_harness_probe_prevents_dispatch(project, monkeypatch, kind, changed):
    from opendirector.agent import harness_generation

    store, pid, session = project
    configs, submit = verified_harness_request(project, kind=kind)
    runner = CreationGeneration(store, configs)
    peer = CreationGeneration(CreationProjects(store.local), configs)
    probing, release = Event(), Event()
    probes, sent = [], []

    async def environment(runtime):
        probes.append(runtime)
        fingerprint = HARNESS_PROOF
        if len(probes) == 2:
            probing.set()
            assert release.wait(10)
            if changed:
                fingerprint = 'b' * 64
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': fingerprint}

    async def generate(source, prompt, **kwargs):
        sent.append(prompt)
        return GeneratedArtifact('md', b'Unexpected dispatch')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    try:
        receipt = await runner.execute(submit, session=session)
        assert receipt.status == 'accepted'
        assert await asyncio.to_thread(probing.wait, 5)
        job = await cancel_from_peer(project, peer)
        release.set()
        final = await runner.wait_for_job(pid, job.id)
        assert not sent
        assert final.status == 'cancelled' and final.cancelRequested and not final.resumeAllowed
        assert not final.asset and not store.snapshot(pid).results
    finally:
        release.set()
        await peer.close()
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('kind', ['text', 'image'])
async def test_disabled_harness_at_startup_explains_how_to_retry(project, monkeypatch, kind):
    from opendirector.agent import harness_generation

    async def environment(runtime):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': HARNESS_PROOF}

    async def unexpected(*args, **kwargs):
        pytest.fail('A disabled capability cannot submit a queued job')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', unexpected)
    store, pid, session = project
    configs, submit = verified_harness_request(project, kind)
    runner = CreationGeneration(store, configs)
    try:
        receipt = await asyncio.to_thread(runner.prepare, submit, session=session)
        assert receipt.status == 'accepted'
    finally:
        await runner.close()
    configs.save_harness_capabilities('codex', [])
    reopened = CreationProjects(LocalProjects(store.local.repository))
    runner = CreationGeneration(reopened, ModelConfigs(reopened.local.repository))
    try:
        await runner.start()
        job, = reopened.snapshot(pid).jobs
        assert job.status == 'failed' and job.recovery == 'retry' and not job.resumeAllowed
        assert job.errorDetails.providerCode == 'harness_settings_changed'
        assert '重新验证' in job.errorDetails.suggestion and not job.asset
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('cached_result', [False, True], ids=['queued', 'cached'])
async def test_harness_recovery_never_generates_under_a_different_cli_account(project, monkeypatch, cached_result):
    from opendirector.agent import harness_generation
    from opendirector.ports.gateway import gateway

    store, pid, session = project
    configs, submit = verified_harness_request(project)
    original = HARNESS_PROOF
    current_fingerprint = original
    probes = []
    sent = []

    async def environment(runtime):
        probes.append(current_fingerprint)
        return {'harnessModelId': 'same-cli-model', 'inputModalities': ['text'], 'verificationFingerprint': current_fingerprint}

    async def generate(source, prompt, **kwargs):
        sent.append(current_fingerprint)
        return GeneratedArtifact('md', b'Dispatched after account switch')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    runner = CreationGeneration(store, configs)
    try:
        receipt = await asyncio.to_thread(runner.prepare, submit, session=session)
        assert receipt.status == 'accepted', receipt
        job_id, = receipt.jobIds
        assert store.snapshot(pid).jobs[0].phase == 'queued'
        pinned = store.snapshot(pid).jobs[0].inputSnapshot.model.harnessVerificationFingerprint
        if cached_result:
            gateway().results(runner.directory(pid), str(job_id)).save('md', b'Original cached screenplay')
    finally:
        await runner.close()

    current_fingerprint = 'b' * 64
    _, revision = configs.harness_for_verification('codex', 'agent', force=True)
    configs.mark_harness_verified('codex', 'agent', revision, current_fingerprint)
    reopened = CreationProjects(LocalProjects(store.local.repository))
    runner = CreationGeneration(reopened, ModelConfigs(reopened.local.repository))
    try:
        await runner.recover(pid, job_id, wait=True)
        snapshot = reopened.snapshot(pid)
        job, = snapshot.jobs
        assert job.inputSnapshot.model.harnessVerificationFingerprint == pinned
        assert not sent
        if cached_result:
            assert probes == [original]
            assert job.status == 'succeeded' and not job.adopted
            assert snapshot.generationSpecs[0].currentResultId is None
            assert snapshot.results[0].jobId == job.id
            stream, _ = runner.assets.open_media(pid, job.asset.assetId)
            with stream:
                assert stream.read() == b'Original cached screenplay'
        else:
            assert probes == [original, current_fingerprint]
            assert job.status == 'failed'
            assert job.errorDetails.providerCode == 'harness_settings_changed'
            assert job.asset is None
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('change', ['account', 'live_account', 'reenabled', 'other_capability'])
async def test_harness_adoption_checks_the_verified_capability_after_dispatch(project, monkeypatch, change):
    from opendirector.agent import harness_generation

    store, pid, session = project
    configs, submit = verified_harness_request(project, kind='image')
    calls = []
    live_fingerprint = HARNESS_PROOF
    image = BytesIO()
    Image.new('RGB', (32, 32), 'red').save(image, 'PNG')

    async def environment(runtime):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': live_fingerprint}

    async def generate(source, prompt, **kwargs):
        nonlocal live_fingerprint
        calls.append(prompt)
        if change == 'live_account':
            live_fingerprint = 'b' * 64
            return GeneratedArtifact('png', image.getvalue())
        if change == 'reenabled':
            configs.save_harness_capabilities('codex', [])
        configs.save_harness_capabilities('codex', ['image', 'agent'])
        kind = 'agent' if change == 'other_capability' else 'image'
        _, revision = configs.harness_for_verification('codex', kind, force=True)
        configs.mark_harness_verified('codex', kind, revision, HARNESS_PROOF if change == 'reenabled' else 'b' * 64)
        return GeneratedArtifact('png', image.getvalue())

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    runner = CreationGeneration(store, configs)
    try:
        receipt = await runner.execute(submit, session=session)
        job = await runner.wait_for_job(pid, receipt.jobIds[0])
        snapshot = store.snapshot(pid)
        result, = snapshot.results
        spec, = snapshot.generationSpecs
        assert job.status == 'succeeded' and job.asset == result.asset
        assert job.adopted == (change == 'other_capability')
        assert spec.currentResultId == (result.id if job.adopted else None)
        if not job.adopted:
            assert send(store, pid, 'result.select', session=session, versions=[ver('generation_spec', spec)],
                        specId=spec.id, resultId=result.id).status == 'applied'
            assert store.snapshot(pid).generationSpecs[0].currentResultId == result.id
        assert len(calls) == 1
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('transcript', ['overlong_line', 'startup_noise', 'truncated_turn'])
async def test_harness_text_stream_preserves_execution_outcome(project, monkeypatch, tmp_path, transcript):
    from opendirector.agent import harness_generation

    store, pid, session = project
    configs, submit = verified_harness_request(project)
    cli = tmp_path / 'text-cli.py'
    marker = tmp_path / 'sent'
    lines = {
        'overlong_line': ['{"type":"turn.started"}', 'x' * 1024],
        'startup_noise': ['Starting the CLI', '{"type":"turn.started"}',
            '{"type":"item.completed","item":{"type":"agent_message","text":"The last tram leaves."}}',
            '{"type":"item.completed"}', '{"type":"turn.completed"}'],
        'truncated_turn': ['Starting the CLI', '{"type":"turn.started"}',
            '{"type":"item.completed","item":{"type":"agent_message","text":"The last tram leaves."}}'],
    }[transcript]
    cli.write_text(
        'import sys\n'
        'from pathlib import Path\n'
        'assert sys.stdin.read()\n'
        'with Path(__file__).with_name("sent").open("a") as marker:\n'
        '    marker.write("submitted\\n")\n'
        f'for line in {lines!r}:\n'
        '    print(line, flush=True)\n'
    )
    spawn = asyncio.create_subprocess_exec

    async def low_read_limit(*args, **kwargs):
        return await spawn(*args, **{**kwargs, 'limit': 128})

    async def environment(runtime, **selected):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': HARNESS_PROOF}

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', low_read_limit)
    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation.prompt_rewrite, 'cli_args', lambda runtime: [sys.executable, str(cli)])
    monkeypatch.setattr(harness_generation.native, 'codex_isolation_flags', lambda args: ())
    runner = CreationGeneration(store, configs)
    try:
        first = await runner.execute(submit, session=session)
        assert first.status == 'accepted'
        job = await runner.wait_for_job(pid, first.jobIds[0])
        if transcript == 'startup_noise':
            assert job.status == 'succeeded' and job.adopted
            stream, _ = runner.assets.open_media(pid, job.asset.assetId)
            with stream:
                assert stream.read() == b'The last tram leaves.'
            assert marker.read_text().splitlines() == ['submitted']
            return
        snapshot = store.snapshot(pid)
        spec, = snapshot.generationSpecs
        item, = snapshot.canvasItems
        retry = parse_command(dict(type='generation.submit', projectId=pid, commandId=uuid4(),
            expectedVersions=[ver('generation_spec', spec), ver('canvas_item', item)],
            payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=item.id, previousJobId=job.id)))
        receipt = await runner.execute(retry, session=session)
        if receipt.jobIds:
            await runner.wait_for_job(pid, receipt.jobIds[0])
        assert marker.read_text().splitlines() == ['submitted']
        assert job.errorDetails.providerCode == 'harness_connection_lost'
        assert job.harness_submission_unconfirmed and job.recovery == 'review'
        assert receipt.status == 'rejected' and receipt.issues[0].code == 'generation_submission_unknown'
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('failure', ['registration', 'catalog', 'disabled', 'unknown', 'invalid'])
async def test_harness_recovery_uses_existing_results_without_resubmission(project, monkeypatch, failure):
    from opendirector.agent import harness_generation

    store, pid, session = project
    configs, submit = verified_harness_request(project, kind='image')
    image = BytesIO()
    Image.new('RGB', (32, 32), 'red').save(image, 'JPEG')
    calls = []

    async def environment(runtime):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': HARNESS_PROOF}

    async def generate(source, prompt, *, before_dispatch, **kwargs):
        await before_dispatch(reported_model='reported-image-model')
        calls.append(prompt)
        if failure == 'unknown':
            raise harness_generation._generation_error('harness_connection_lost')
        if failure == 'invalid':
            raise harness_generation._generation_error('harness_image_invalid', terminal=True)
        return GeneratedArtifact('jpg', image.getvalue())

    def failed_save(*args, **kwargs):
        raise OSError('storage unavailable')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    runner = CreationGeneration(store, configs)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(runner, '_register_output', failed_save)
            if failure == 'catalog':
                checkpoint = runner.checkpoint

                def failed_terminal_checkpoint(project_id, task, pinned):
                    if task['status'] == 'failed':
                        raise OSError('storage unavailable')
                    return checkpoint(project_id, task, pinned)

                patch.setattr(runner, 'checkpoint', failed_terminal_checkpoint)
            receipt = await runner.execute(submit, session=session)
            job = await runner.wait_for_job(pid, receipt.jobIds[0])
        if failure == 'catalog':
            assert job.status == 'running' and job.harnessExecutionModelId is None
            await runner.close()
            store = CreationProjects(LocalProjects(store.local.repository))
            runner = CreationGeneration(store, ModelConfigs(store.local.repository))
        else:
            assert job.status == 'failed'
            assert job.recovery == {'registration': 'local', 'disabled': 'local', 'unknown': 'review', 'invalid': 'retry'}[failure]
        if failure == 'disabled':
            configs.save_harness_capabilities('codex', [])
        await runner.recover(pid, job.id, explicit=True, wait=True)
        recovered = runner.get_job(pid, job.id)
        assert len(calls) == 1
        if failure in {'registration', 'catalog', 'disabled'}:
            assert recovered.status == 'succeeded' and recovered.adopted == (failure != 'disabled')
            assert recovered.harnessExecutionModelId == 'reported-image-model'
            stream, _ = runner.assets.open_media(pid, recovered.asset.assetId)
            with stream:
                assert stream.read() == image.getvalue()
            if not recovered.adopted:
                snapshot = store.snapshot(pid)
                spec, = snapshot.generationSpecs
                result, = snapshot.results
                assert send(store, pid, 'result.select', session=session, versions=[ver('generation_spec', spec)],
                            specId=spec.id, resultId=result.id).status == 'applied'
                assert store.snapshot(pid).generationSpecs[0].currentResultId == result.id
                assert len(calls) == 1
        else:
            assert not recovered.asset
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_harness_stages_large_reference_images_within_raw_byte_budget(project, monkeypatch):
    from random import Random

    from opendirector.agent import harness_generation

    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    configs.save_harness_capabilities('codex', ['image'])
    _, revision = configs.harness_for_verification('codex', 'image')
    configs.mark_harness_verified('codex', 'image', revision, HARNESS_PROOF, input_modalities=['text', 'image'])
    target, spec = configure(project, configs.harness_sources()[0], kind='image')
    inputs = []
    for ordinal in range(5):
        image = BytesIO()
        Image.frombytes('RGB', (1600, 1660), Random(ordinal).randbytes(1600 * 1660 * 3)).save(image, 'PNG', compress_level=0)
        handle, name = uuid4(), f'reference-{ordinal}.png'
        upload = CreationAssets(store).uploads.begin(pid, handle, session, name, expected_kind='image')
        upload.write(image.getvalue())
        upload.finish()
        assert send(store, pid, 'asset.import', session=session, uploadHandle=handle,
                    name=name, expectedKind='image').status == 'applied'
        snapshot = store.snapshot(pid)
        asset = next(item for item in snapshot.assets if item.name == name)
        spec = next(item for item in snapshot.generationSpecs if item.id == spec.id)
        target = next(item for item in snapshot.canvasItems if item.id == target.id)
        linked = send(store, pid, 'reference.add', session=session,
            versions=[ver('canvas_item', target), ver('generation_spec', spec)],
            reference=dict(id=uuid4(), projectId=pid, binding='pinned', source=asset_ref(asset), targetSpecId=spec.id, order=ordinal))
        assert linked.status == 'applied', linked
        inputs.append(asset.metadata.size)

    async def environment(runtime):
        assert runtime == 'codex'
        return {'harnessModelId': 'fixture-vision', 'inputModalities': ['text', 'image'], 'verificationFingerprint': HARNESS_PROOF}

    seen = []
    async def codex_image(parts, model, *, before_dispatch):
        await before_dispatch()
        assert model == 'fixture-vision'
        seen.extend(len(b64decode(part['image_url']['url'].partition(',')[2])) for part in parts if part['type'] == 'image_url')
        image = BytesIO()
        Image.new('RGB', (32, 32)).save(image, 'PNG')
        return GeneratedArtifact('png', image.getvalue())

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'codex_image', codex_image)
    runner = CreationGeneration(store, configs)
    try:
        snapshot = store.snapshot(pid)
        spec = next(item for item in snapshot.generationSpecs if item.id == spec.id)
        target = next(item for item in snapshot.canvasItems if item.id == target.id)
        submit = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
            payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
        assert (await runner.execute(submit, session=session)).status == 'accepted'
        await asyncio.gather(*(worker.future for worker in runner.jobs.values()))
        job, = store.snapshot(pid).jobs
        assert job.status == 'succeeded' and job.adopted, job.errorDetails
        assert seen == inputs
    finally:
        await runner.close()


@pytest.mark.parametrize('kind', ['text', 'image'])
@pytest.mark.parametrize('source', ['at-limit', 'over-limit', 'heic', 'heif'])
def test_harness_reference_admission(project, monkeypatch, kind, source):
    from pathlib import Path
    from unittest.mock import AsyncMock
    from opendirector.agent import harness_generation
    from opendirector.application.creation.creation_canvas import CreationCanvas
    from opendirector.domain.rule_facts import TEXT_REFERENCE_BYTES
    from test_creation_assets import import_asset

    store, pid, session = project
    if source in {'heic', 'heif'}:
        path = Path(__file__).resolve().parents[2] / 'fixtures' / 'heif' / f'oriented.{source}'
        asset, _, _ = import_asset(project, path.name, path.read_bytes())
    else:
        text = '文' + 'x' * (TEXT_REFERENCE_BYTES - 3)
        if source == 'over-limit':
            text += 'x'
        _, asset = text_material(project, text=text)
    configs, submit = verified_harness_request(project, kind, reference=asset)

    async def environment(runtime):
        return {'harnessModelId': 'fixture-vision', 'inputModalities': ['text', 'image'], 'verificationFingerprint': HARNESS_PROOF}

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    runner = CreationGeneration(store, configs)
    generate = AsyncMock()
    monkeypatch.setattr(harness_generation, 'generate', generate)
    capabilities = CreationCanvas(store).projection(pid)['capabilities']
    check = runner.precheck(store.snapshot(pid), (submit.payload.specId,))
    receipt = runner.prepare(submit, session=session)
    assert capabilities[str(submit.payload.originItemId)].canGenerate == check['allReady']
    generate.assert_not_called()
    if source == 'at-limit':
        assert check['allReady'] and receipt.status == 'accepted'
        assert len(store.snapshot(pid).jobs) == 1
    else:
        assert not check['allReady'] and receipt.status == 'rejected'
        assert check['items'][0]['issues'][0]['code'] == receipt.issues[0].code == 'reference_invalid'
        assert not store.snapshot(pid).jobs


@pytest.mark.anyio
async def test_harness_text_submission_enforces_the_catalog_image_count(project, monkeypatch):
    from opendirector.agent import harness_generation

    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    configs.save_harness_capabilities('codex', ['agent'])
    _, revision = configs.harness_for_verification('codex', 'agent')
    configs.mark_harness_verified('codex', 'agent', revision, HARNESS_PROOF, input_modalities=['text', 'image'])
    config, = configs.harness_sources()
    target, spec = configure(project, config)
    limit = config['inputRules']['maxImages']
    assert limit == 8
    for ordinal in range(limit + 1):
        _, asset = image_material(project, f'Reference {ordinal}')
        snapshot = store.snapshot(pid)
        spec = next(item for item in snapshot.generationSpecs if item.id == spec.id)
        target = next(item for item in snapshot.canvasItems if item.id == target.id)
        linked = send(store, pid, 'reference.add', session=session,
            versions=[ver('canvas_item', target), ver('generation_spec', spec)],
            reference=dict(id=uuid4(), projectId=pid, binding='pinned', source=asset_ref(asset), targetSpecId=spec.id, order=ordinal))
        assert linked.status == 'applied', linked

    async def environment(runtime):
        return {'harnessModelId': 'fixture-vision', 'inputModalities': ['text', 'image'], 'verificationFingerprint': HARNESS_PROOF}

    async def generate(*args, **kwargs):
        return GeneratedArtifact('md', b'Simulated text.')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    runner = CreationGeneration(store, configs)
    try:
        snapshot = store.snapshot(pid)
        spec = next(item for item in snapshot.generationSpecs if item.id == spec.id)
        target = next(item for item in snapshot.canvasItems if item.id == target.id)
        check = await asyncio.to_thread(runner.precheck, snapshot, (spec.id,))
        assert not check['allReady']
        submit = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
            payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
        receipt = await runner.execute(submit, session=session)
        assert receipt.status == 'rejected' and '最多支持 8 张图片' in receipt.issues[0].message, receipt
        from opendirector_api.localization import localized_pipeline_issue
        issue = receipt.issues[0].model_dump(mode='json')
        assert check['items'][0]['issues'][0]['code'] == issue['code'] == 'image_input_count'
        english = localized_pipeline_issue('en-US', issue)
        chinese = localized_pipeline_issue('zh-CN', issue)
        assert english['message'] == 'Up to 8 images; 9 added.'
        assert chinese['message'] == issue['message']
        assert english['localizedMessages'] == chinese['localizedMessages'] == {
            'en-US': english['message'], 'zh-CN': chinese['message'],
        }
        assert store.snapshot(pid).jobs == ()
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_codex_submission_requires_reverification_after_proof_changes(project, monkeypatch):
    from opendirector.agent import harness_generation

    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    configs.save_harness_capabilities('codex', ['agent'])
    _, revision = configs.harness_for_verification('codex', 'agent')
    configs.mark_harness_verified('codex', 'agent', revision, 'codex-previous-proof', input_modalities=['text', 'image'])
    config, = configs.harness_sources()
    target, spec = configure(project, config)
    _, reference = image_material(project, 'Codex image reference')
    linked = send(store, pid, 'reference.add', session=session,
        versions=[ver('canvas_item', target), ver('generation_spec', spec)],
        reference=dict(id=uuid4(), projectId=pid, binding='pinned', source=asset_ref(reference), targetSpecId=spec.id))
    assert linked.status == 'applied'
    snapshot = store.snapshot(pid)
    target = next(item for item in snapshot.canvasItems if item.id == target.id)
    spec = next(item for item in snapshot.generationSpecs if item.id == spec.id)

    async def environment(runtime):
        assert runtime == 'codex'
        return {'harnessModelId': 'fixture-text-only', 'inputModalities': ['text'],
                'verificationFingerprint': 'codex-current-proof'}

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    runner = CreationGeneration(store, configs)
    try:
        submit = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
            payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
        receipt = await runner.execute(submit, session=session)
        assert receipt.status == 'rejected'
        assert '重新验证' in receipt.issues[0].message
        assert receipt.issues[0].code == 'harness_settings_changed'
        checked = await asyncio.to_thread(runner.precheck, store.snapshot(pid), (spec.id,))
        assert checked['blockedSpecs'] == 1
        assert not store.snapshot(pid).jobs
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_cancel_wins_over_an_in_flight_running_checkpoint(tmp_path_factory):
    for peer_cancel in [False, True]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            project = make_project_case(tmp_path)
            await check_cancel_wins_over_an_in_flight_running_checkpoint(project, monkeypatch, peer_cancel)


async def check_cancel_wins_over_an_in_flight_running_checkpoint(project, monkeypatch, peer_cancel):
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
@pytest.mark.parametrize('resolved_model', ['claude-pinned', None])
@pytest.mark.parametrize('reply', ['result_only', 'complete', 'last_block', 'failed'])
async def test_claude_cli_text_is_adopted_without_api_model(project, monkeypatch, tmp_path, resolved_model, reply):
    import sys

    from opendirector.agent import catalog, harness_generation, prompt_rewrite, runtime

    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    configs.save_harness_capabilities('claude', ['agent'])
    script = tmp_path / 'claude_fixture.py'
    script.write_text(f"""
import json
import sys

expected = {resolved_model!r}
if expected is None:
    assert '--model' not in sys.argv
else:
    assert sys.argv[sys.argv.index('--model') + 1] == expected
assert '--no-session-persistence' in sys.argv
assert sys.argv[sys.argv.index('--setting-sources') + 1] == 'user'
assert json.loads(sys.argv[sys.argv.index('--settings') + 1])['disableAllHooks'] is True
assert '--disable-slash-commands' in sys.argv
assert sys.argv[sys.argv.index('--tools') + 1] == ''
assert '--strict-mcp-config' in sys.argv
assert json.loads(sys.argv[sys.argv.index('--mcp-config') + 1]) == {{'mcpServers': {{}}}}
message = json.loads(sys.stdin.readline())['message']
assert message['content'] == [{{'type': 'text', 'text': 'Use the source'}}]
reply = {reply!r}
if reply == 'complete':
    print(json.dumps(dict(type='system', subtype='init', model='claude-reported')))
if reply != 'result_only':
    def block(identity, kind, text):
        print(json.dumps(dict(type='assistant', message=dict(id=identity, content=[dict(type=kind, text=text)]))))
    block('earlier', 'text', 'Do not include this.')
    block('final', 'text', 'Text from the ')
    block('final', 'thinking', 'Do not include this either.')
    block('final', 'text', 'simulated Claude CLI')
result = 'simulated Claude CLI' if reply == 'last_block' else 'Text from the simulated Claude CLI'
print(json.dumps(dict(type='result', subtype='success', result=result, is_error=reply == 'failed')))
""", encoding='utf-8')

    async def readiness(engine, *, account_identity):
        assert engine == 'claude'
        account_identity['account'] = 'fixture'
        return 'ready'

    async def choices(engine):
        assert engine == 'claude'
        return [{'id': 'default', 'label': resolved_model or 'Claude default', 'isDefault': True,
                 'resolvedModel': resolved_model}]

    monkeypatch.setattr(runtime, 'runtime_readiness', readiness)
    monkeypatch.setattr(catalog, 'model_choices', choices)
    monkeypatch.setattr(prompt_rewrite, 'cli_args', lambda _runtime: [sys.executable, str(script)])
    env = await harness_generation.generation_environment('claude')
    _, revision = configs.harness_for_verification('claude', 'agent')
    configs.mark_harness_verified('claude', 'agent', revision, env['verificationFingerprint'])
    config, = configs.harness_sources()
    target, spec = configure(project, config)
    assert configs.list() == []
    runner = CreationGeneration(store, configs)
    try:
        submit = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=[ver('canvas_item', target), ver('generation_spec', spec)],
            payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
        receipt = await runner.execute(submit, session=session)
        assert receipt.status == 'accepted'
        await asyncio.gather(*(job.future for job in runner.jobs.values()))
        job, = store.snapshot(pid).jobs
        if reply == 'failed':
            assert job.status == 'failed' and not job.adopted and job.asset is None
            return
        assert job.status == 'succeeded', job.errorDetails
        assert job.adopted and job.inputSnapshot.model.url == 'harness://claude'
        assert job.inputSnapshot.model.harnessModelId == resolved_model
        assert job.harnessExecutionModelId == ('claude-reported' if reply == 'complete' else None)
        assert job.inputSnapshot.model.inputModalities == ('text',)
        stream, asset = runner.assets.open_media(pid, job.asset.assetId)
        with stream:
            assert stream.read() == b'Text from the simulated Claude CLI'
        assert asset.provenance.jobId == job.id
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('automatic', [True, False])
async def test_existing_codex_image_source_takes_precedence(project, monkeypatch, tmp_path, automatic):
    from opendirector.agent import harness_generation
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools

    store, pid, session = project
    configs, submit = verified_harness_request(project, kind='image')
    api = configs.save('image', 'http://127.0.0.1:9/v1', 'configured-image', '',
                       connection_type='self_hosted', protocol='openai', auth_mode='none', capability_auto_check=False)
    calls = []

    async def environment(runtime):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': HARNESS_PROOF}

    async def generate(source, prompt, **kwargs):
        calls.append(source)
        image = BytesIO()
        Image.new('RGB', (32, 32), 'green').save(image, 'PNG')
        return GeneratedArtifact('png', image.getvalue())

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    runner = CreationGeneration(store, configs)
    run = RunContext(runtime='codex', project_id=pid, turn_id=uuid4(), session=session,
        directory=tmp_path, config=None, messages=[], selected_skills=[], model_selections={'image': api['id']},
        automatic_image_selection=automatic)
    gateway = ToolGateway(AgentTools(store, runner, configs), run)
    try:
        arguments = submit.model_dump(mode='json', exclude={'commandId', 'projectId'})
        response = await gateway.call('image', 'execute_command', arguments)
        assert response.value['status'] == 'accepted', response.value
        await asyncio.gather(*(job.future for job in runner.jobs.values()))
        job, = store.snapshot(pid).jobs
        assert job.status == 'succeeded' and job.adopted and len(calls) == 1
        assert job.inputSnapshot.model.url == 'harness://codex'
    finally:
        await gateway.close()
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('to_codex', [True, False])
@pytest.mark.parametrize('edit', ['direct', 'batch', 'restore', 'restore-current', 'restore-prompt-edit',
                                  'restore-settings', 'undo', 'redo'])
@pytest.mark.parametrize('selection', ['explicit', 'automatic', 'original', 'none'])
async def test_existing_image_node_source_across_turns(project, tmp_path, monkeypatch, to_codex, edit, selection):
    from opendirector.agent import harness_generation
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools
    from opendirector.application.creation.creation_history import CreationHistory

    def version(kind, obj):
        return dict(objectType=kind, id=str(obj.id), revision=obj.revision)

    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    configs.save_harness_capabilities('codex', ['image'])
    _, revision = configs.harness_for_verification('codex', 'image')
    configs.mark_harness_verified('codex', 'image', revision, HARNESS_PROOF)
    codex = configs.harness_sources()[0]
    api = configs.save('image', 'http://127.0.0.1:9/v1', 'configured-image', '',
                       connection_type='self_hosted', protocol='openai', auth_mode='none', capability_auto_check=False)
    initial, chosen = (api, codex) if to_codex else (codex, api)
    target, spec = configure(project, initial, kind='image')
    historical = initial if edit == 'restore-current' else chosen
    changed = spec.model_copy(update={'modelConfigId': UUID(historical['id']), 'prompt': 'A rainy station'})
    restores_model = edit in {'restore', 'restore-current', 'restore-prompt-edit'}
    restores_settings = restores_model or edit == 'restore-settings'
    if restores_settings or edit in {'undo', 'redo'}:
        saved = send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)], spec=changed)
        assert saved.status == 'applied'
        previous = store.snapshot(pid).generationSpecs[-1]
        if edit == 'redo':
            reset = send(store, pid, 'history.undo', session=session, versions=[ver('generation_spec', previous)],
                         targetCommandId=saved.commandId)
        else:
            reset = send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', previous)],
                         spec=spec.model_copy(update={'revision': previous.revision}))
        assert reset.status == 'applied'
        spec = store.snapshot(pid).generationSpecs[-1]
    expected_prompt = changed.prompt
    if edit == 'restore-prompt-edit':
        expected_prompt = 'A rainy station at dawn'
        restore = CreationHistory.execute

        def edit_prompt_after_restore(history, command, **kwargs):
            receipt = restore(history, command, **kwargs)
            if command.type == 'generationSpec.restore' and receipt.status == 'applied':
                current = store.snapshot(pid).generationSpecs[-1]
                revised = send(store, pid, 'generationSpec.update', session=session,
                               versions=[ver('generation_spec', current)],
                               spec=current.model_copy(update={'prompt': expected_prompt}))
                assert revised.status == 'applied'
            return receipt

        monkeypatch.setattr(CreationHistory, 'execute', edit_prompt_after_restore)
    output = BytesIO()
    Image.new('RGB', (32, 32)).save(output, 'PNG')
    calls = []

    async def environment(runtime):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': HARNESS_PROOF}

    async def generate(source, prompt, **kwargs):
        calls.append(source['id'])
        return GeneratedArtifact('png', output.getvalue())

    class ImageProvider(Provider):
        async def generate(self, config, task, submitted):
            calls.append(config['id'])
            return 'png', output.getvalue()

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    runner = CreationGeneration(store, configs, ImageProvider())

    def start_turn():
        preference = initial if selection == 'original' else chosen
        run = RunContext(runtime='codex', project_id=pid, turn_id=uuid4(), session=session, directory=tmp_path,
            config=None, messages=[], selected_skills=[],
            model_selections={} if selection == 'none' else {'image': preference['id']},
            automatic_image_selection=selection == 'automatic')
        return ToolGateway(AgentTools(store, runner, configs), run)

    gateway = start_turn()
    try:
        operation = dict(type='generationSpec.update', payload=dict(spec=changed.model_dump(mode='json')))
        versions = [version('generation_spec', spec)]
        if restores_settings:
            operation = dict(type='generationSpec.restore', payload=dict(specId=str(spec.id), commandId=str(saved.commandId)))
            if restores_model:
                operation['payload']['restoreModel'] = True
        elif edit in {'undo', 'redo'}:
            command_id = reset.commandId if edit == 'undo' else saved.commandId
            operation = dict(type=f'history.{edit}', payload=dict(targetCommandId=str(command_id)))
        elif edit == 'batch':
            move = dict(type='canvas.move', payload=dict(items=[dict(itemId=str(target.id), position=dict(x=30, y=50))]))
            operation = dict(type='creation.batch', payload=dict(operations=[move, operation]))
            versions.append(version('canvas_item', target))
        update = await gateway.call('switch', 'execute_command', dict(**operation, expectedVersions=versions))
        snapshot = store.snapshot(pid)
        if restores_settings:
            assert update.value['status'] == 'applied', update.value
            spec = snapshot.generationSpecs[-1]
            assert str(spec.modelConfigId) == (historical if restores_model else initial)['id']
            assert spec.prompt == expected_prompt
        else:
            assert update.value['status'] == 'rejected', update.value
            assert update.value['issues'][0]['code'] == 'harness_image_selection_changed'
        assert snapshot.generationSpecs[-1] == spec and snapshot.canvasItems[-1] == target
        assert not snapshot.jobs and not calls
        if edit != 'restore-prompt-edit':
            await gateway.close()
            gateway = start_turn()
        target, spec = snapshot.canvasItems[-1], snapshot.generationSpecs[-1]
        response = await gateway.call('submit', 'execute_command', dict(type='generation.submit',
            expectedVersions=[version('canvas_item', target), version('generation_spec', spec)],
            payload=dict(specId=str(spec.id), originItemId=str(target.id), expectedSpecRevision=spec.revision)))
        assert response.value.get('status') == 'accepted', response.value
        await asyncio.gather(*(job.future for job in runner.jobs.values()))
        published = store.snapshot(pid)
        job, = published.jobs
        expected = historical if restores_model else initial
        assert job.status == 'succeeded' and job.adopted and calls == [expected['id']]
        assert str(published.generationSpecs[-1].modelConfigId) == expected['id']
        assert str(job.inputSnapshot.model.modelConfigId) == expected['id']
    finally:
        await gateway.close()
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('command', ['generationSpec.create', 'canvas.createGeneration'])
@pytest.mark.parametrize('draft', [True, False])
async def test_assistant_checks_new_image_source_before_saving(project, tmp_path, monkeypatch, command, draft):
    from opendirector.application.creation.creation_canvas import CreationCanvas
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools
    from opendirector.domain.creation.harness_sources import harness_config_id

    store, pid, session = project
    selected = harness_config_id('codex', 'image')
    configs = ModelConfigs(store.local.repository)
    configs.save_harness_capabilities('codex', ['image'])
    _, revision = configs.harness_for_verification('codex', 'image')
    configs.mark_harness_verified('codex', 'image', revision, HARNESS_PROOF)
    monkeypatch.setattr(CreationCanvas, '_harness_environment', staticmethod(
        lambda *_args, **_kwargs: {'verificationFingerprint': HARNESS_PROOF}))
    run = RunContext(runtime='codex', project_id=pid, turn_id=uuid4(), session=session,
        directory=tmp_path, config=None, messages=[], selected_skills=[], model_selections={'image': selected})
    gateway = ToolGateway(AgentTools(store, None, configs), run)
    spec = dict(id=str(uuid4()), projectId=str(pid), kind='image', purpose='generation', modelConfigId=str(uuid4()))
    payload = dict(spec=spec)
    if command == 'canvas.createGeneration':
        payload['item'] = dict(id=str(uuid4()), projectId=str(pid), kind='image', title='Station',
                               binding=dict(role='generation', objectRef=dict(id=spec['id'])))
    try:
        rejected = await gateway.call('wrong', 'execute_command', dict(type=command, payload=payload))
        assert rejected.value.get('status') == 'rejected', rejected.value
        assert rejected.value['issues'][0]['code'] == 'harness_image_selection_changed'
        snapshot = store.snapshot(pid)
        assert not snapshot.generationSpecs and not snapshot.canvasItems and not snapshot.jobs
        spec['modelConfigId'] = None if draft else selected
        saved = await gateway.call('chosen', 'execute_command', dict(type=command, payload=payload))
        assert saved.value.get('status') == 'applied', saved.value
        assert store.snapshot(pid).generationSpecs[-1].modelConfigId == (None if draft else UUID(selected))
    finally:
        await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('retired', [True, False])
@pytest.mark.parametrize('prefer_harness', [True, False])
async def test_assistant_checks_only_available_image_preferences_for_new_nodes(
    project, tmp_path, monkeypatch, retired, prefer_harness,
):
    from opendirector.application.creation.creation_canvas import CreationCanvas
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools

    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    api = configs.save('image', 'http://127.0.0.1:9/v1', 'former-image', '', connection_type='self_hosted',
                       protocol='openai', auth_mode='none', capability_auto_check=False)
    configs.save_harness_capabilities('codex', ['image'])
    _, revision = configs.harness_for_verification('codex', 'image')
    configs.mark_harness_verified('codex', 'image', revision, HARNESS_PROOF)
    monkeypatch.setattr(CreationCanvas, '_harness_environment', staticmethod(
        lambda *_args, **_kwargs: {'verificationFingerprint': HARNESS_PROOF}))
    codex, = configs.harness_sources(runtime='codex')
    preferred, available = (codex, api) if prefer_harness else (api, codex)
    run = RunContext(runtime='codex', project_id=pid, turn_id=uuid4(), session=session,
        directory=tmp_path, config=None, messages=[], selected_skills=[], model_selections={'image': preferred['id']})
    gateway = ToolGateway(AgentTools(store, None, configs), run)
    try:
        if retired and prefer_harness:
            configs.save_harness_capabilities('codex', [])
        elif retired:
            configs.delete(api['id'])
        spec = dict(id=str(uuid4()), projectId=str(pid), kind='image', purpose='generation', modelConfigId=available['id'])
        item = dict(id=str(uuid4()), projectId=str(pid), kind='image', title='Station',
                    binding=dict(role='generation', objectRef=dict(id=spec['id'])))
        result = await gateway.call('new-image', 'execute_command',
                                    dict(type='canvas.createGeneration', payload=dict(spec=spec, item=item)))
        snapshot = store.snapshot(pid)
        if retired:
            assert result.value.get('status') == 'applied', result.value
            assert str(snapshot.generationSpecs[0].modelConfigId) == available['id']
        else:
            assert result.value['status'] == 'rejected', result.value
            assert result.value['issues'][0]['code'] == 'harness_image_selection_changed'
            assert not snapshot.generationSpecs and not snapshot.canvasItems
    finally:
        await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('batch', [False, True])
@pytest.mark.parametrize('kind', ['image', 'text'])
async def test_assistant_uses_the_current_catalog_when_assigning_a_harness_source(project, tmp_path, monkeypatch, batch, kind):
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools
    from opendirector.application.creation.creation_canvas import CreationCanvas

    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    model_kind = 'agent' if kind == 'text' else kind
    api = configs.save(model_kind, 'http://127.0.0.1:9/v1', 'available-model', '', connection_type='self_hosted',
                       protocol='openai', auth_mode='none', capability_auto_check=False)
    configs.save_harness_capabilities('codex', [model_kind])
    _, revision = configs.harness_for_verification('codex', model_kind)
    configs.mark_harness_verified('codex', model_kind, revision, HARNESS_PROOF)
    codex, = configs.harness_sources(runtime='codex')
    probes = []

    def current_environment(_configs, runtime, *, model_id=None):
        probes.append((runtime, model_id))
        return {'verificationFingerprint': 'b' * 64, 'imageVerificationFingerprint': 'b' * 64}

    monkeypatch.setattr(CreationCanvas, '_harness_environment', staticmethod(current_environment))
    run = RunContext(runtime='codex', project_id=pid, turn_id=uuid4(), session=session, directory=tmp_path,
                     config=None, messages=[], selected_skills=[], runtime_model='selected-image-model',
                     model_selections={'image': codex['id']} if kind == 'image' else {})
    gateway = ToolGateway(AgentTools(store, None, configs), run)
    try:
        discovery = await gateway.call('discover', 'read_project', {})
        assert [model['id'] for model in discovery.value['models'] if model['kind'] == model_kind] == [api['id']]
        for name, source in [('stale', codex), ('available', api)]:
            spec = dict(id=str(uuid4()), projectId=str(pid), kind=kind, purpose='generation', modelConfigId=source['id'])
            command = dict(type='generationSpec.create', payload=dict(spec=spec))
            if batch:
                item = dict(id=str(uuid4()), projectId=str(pid), kind=kind, title='Station',
                            binding=dict(role='generation', objectRef=dict(id=spec['id'])))
                command = dict(type='creation.batch', payload=dict(operations=[
                    dict(type='canvas.createGeneration', payload=dict(spec=spec, item=item))]))
            result = await gateway.call(name, 'execute_command', command)
            if name == 'stale':
                assert result.value.get('status') == 'rejected', result.value
                assert result.value['issues'][0]['code'] == 'harness_settings_changed'
                assert not store.snapshot(pid).generationSpecs
            else:
                assert result.value.get('status') == 'applied', result.value
        persisted, = store.snapshot(pid).generationSpecs
        assert str(persisted.modelConfigId) == api['id']
        assert probes == [('codex', 'selected-image-model')] * (3 if kind == 'image' else 2)
    finally:
        await gateway.close()


@pytest.mark.anyio
async def test_assistant_uses_a_source_saved_on_canvas_during_the_turn(project, tmp_path, monkeypatch):
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools
    from opendirector.application.creation.creation_canvas import CreationCanvas
    from opendirector.domain.creation.harness_sources import harness_config_id

    store, pid, session = project
    def unexpected_catalog(*args, **kwargs):
        pytest.fail('Regenerating or attempting to edit a configured node must not reload the Harness catalog')

    monkeypatch.setattr(CreationCanvas, 'model_catalog', unexpected_catalog)
    configs = ModelConfigs(store.local.repository)
    api = configs.save('image', 'http://127.0.0.1:9/v1', 'configured-image', '',
                       connection_type='self_hosted', protocol='openai', auth_mode='none', capability_auto_check=False)
    target, spec = configure(project, {'id': harness_config_id('codex', 'image')}, kind='image')
    output = BytesIO()
    Image.new('RGB', (64, 64)).save(output, 'PNG')
    calls = []

    class ImageProvider(Provider):
        async def generate(self, config, task, submitted):
            calls.append(config['id'])
            return 'png', output.getvalue()

    runner = CreationGeneration(store, configs, ImageProvider())
    run = RunContext(runtime='codex', project_id=pid, turn_id=uuid4(), session=session,
        directory=tmp_path, config=None, messages=[], selected_skills=[])
    gateway = ToolGateway(AgentTools(store, runner, configs), run)
    try:
        saved = send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
                     spec=spec.model_copy(update={'modelConfigId': UUID(api['id'])}))
        assert saved.status == 'applied'
        current, = store.snapshot(pid).generationSpecs
        stale = spec.model_copy(update={'revision': current.revision})
        current_version = {**ver('generation_spec', current), 'id': str(current.id)}
        rejected = await gateway.call('change', 'execute_command', dict(type='generationSpec.update',
            expectedVersions=[current_version], payload=dict(spec=stale.model_dump(mode='json'))))
        assert rejected.value['status'] == 'rejected', rejected.value
        assert rejected.value['issues'][0]['code'] == 'harness_image_selection_changed'
        response = await gateway.call('image', 'execute_command', dict(type='generation.submit',
            expectedVersions=[{**ver('canvas_item', target), 'id': str(target.id)}, current_version],
            payload=dict(specId=str(current.id), originItemId=str(target.id), expectedSpecRevision=current.revision)))
        assert response.value['status'] == 'accepted', response.value
        await asyncio.gather(*(job.future for job in runner.jobs.values()))
        assert calls == [api['id']]
        assert store.snapshot(pid).jobs[0].status == 'succeeded'
    finally:
        await gateway.close()
        await runner.close()


@pytest.mark.anyio
async def test_image_preset_freezes_the_instructions_for_the_available_inputs(tmp_path_factory):
    for preset_key, with_reference, face_emphasis, user_prompt, steps in [
        ('four-view', False, False, '蓝色外套和短发', (FOUR_VIEW_TEXT,)),  # 'four-view-text'
        ('four-view', False, True, '', (FOUR_VIEW_FACE_TEXT,)),  # 'four-view-text-face-emphasis'
        ('four-view', True, False, '', PRESETS['four-view'].prompts),  # 'four-view-reference'
        ('four-view', 'duplicate', False, '', PRESETS['four-view'].prompts),  # 'four-view-duplicate-image'
        ('four-view', True, True, '', (FOUR_VIEW_FACE_EMPHASIS,)),  # 'four-view-reference-face-emphasis'
        *(
            (key, with_image, False, '' if with_image else '暖色调，主体偏左。',
             preset.prompts if with_image else preset.text_prompts)
            for key, preset in PRESETS.items() if key != 'four-view'
            for with_image in (False, True)
        ),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        await check_image_preset_freezes_the_instructions_for_the_available_inputs(project, preset_key, with_reference, face_emphasis, user_prompt, steps)


async def check_image_preset_freezes_the_instructions_for_the_available_inputs(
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
async def test_result_registration_uses_one_extension_when_the_node_title_has_one(tmp_path_factory):
    for title in ['Output.md', 'Output.md.md']:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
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
async def test_hidden_reference_keeps_structured_prompt_and_real_frozen_input(tmp_path_factory):
    for hidden_by in ['source', 'group']:
        for binding in ['follow_current', 'pinned']:
            tmp_path = tmp_path_factory.mktemp('case')
            project = make_project_case(tmp_path)
            await check_hidden_reference_keeps_structured_prompt_and_real_frozen_input(project, binding, hidden_by)


async def check_hidden_reference_keeps_structured_prompt_and_real_frozen_input(project, binding, hidden_by):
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

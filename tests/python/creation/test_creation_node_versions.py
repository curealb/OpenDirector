from test_creation_canvas_service import make_project_case
import asyncio
from contextlib import AsyncExitStack
from copy import deepcopy
from io import BytesIO
from uuid import UUID, uuid4

import pytest
from opendirector.application.creation.creation_canvas import CreationCanvas, asset_ref, resolved_inputs
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.application.creation.creation_history import CreationHistory
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.generation import GenerationError, GenerationFailure
from opendirector.infrastructure.creation_projects import CreationProjects, object_index
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.generation_errors import transport_failure
from PIL import Image
from project_paths import project_dir
from test_creation_canvas_service import media, project, send, text_material, ver
from test_creation_generation_service import Provider, anyio_backend, configure, runtime

pytestmark = pytest.mark.cpu


# Creation node versions

# Full historical adoption restores one editable transaction, never execution facts.


def versions(snapshot):
    return [ver(kind, obj) for (kind, _), obj in object_index(snapshot).items()]


def apply(store, pid, session, target, asset, policy='follow_current', expected=None):
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='canvas.applyVersion',
        expectedVersions=expected or versions(store.snapshot(pid)),
        payload=dict(itemId=target.id, asset=asset_ref(asset), referencePolicy=policy)))
    return command, store.execute(command, session=session)


async def generated(project):
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    source, original = text_material(project)
    target, spec = configure(project, config)
    ref_id = uuid4()
    assert send(store, pid, 'reference.add', session=session, versions=versions(store.snapshot(pid)),
        reference=dict(id=ref_id, projectId=pid, targetSpecId=spec.id, binding='follow_current', source=dict(id=source.id))).status == 'applied'
    content = [dict(type='text', text='Before '), dict(type='reference', referenceId=ref_id),
               dict(type='text', text=' after '), dict(type='reference', referenceId=ref_id)]
    assert send(store, pid, 'generationSpec.setPrompt', session=session, versions=versions(store.snapshot(pid)),
        specId=spec.id, prompt='', promptContent=content).status == 'applied'
    spec = store.snapshot(pid).generationSpecs[-1]
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=versions(store.snapshot(pid)),
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    provider.finish.set()
    receipt = await runner.execute(command, session=session)
    assert receipt.status == 'accepted', receipt
    await asyncio.wait_for(provider.started.wait(), 3)
    await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
    await runner.close()
    state = store.snapshot(pid)
    assert state.jobs[-1].status == 'succeeded'
    return source, original, target, spec, ref_id, state.assets[-1], config


@pytest.mark.anyio
async def test_assistant_apply_version_requires_explicit_historical_model(project):
    from opendirector.domain.creation.harness_sources import harness_config_id

    store, pid, session = project
    _, _, node, _, _, output, original = await generated(project)
    snapshot = store.snapshot(pid)
    spec = snapshot.generationSpecs[-1]
    codex = UUID(harness_config_id('codex', 'agent'))
    assert send(store, pid, 'generationSpec.update', session=session, versions=versions(snapshot),
                spec=spec.model_copy(update={'modelConfigId': codex})).status == 'applied'
    before = store.snapshot(pid)
    payload = dict(itemId=node.id, asset=asset_ref(output))
    history = CreationHistory(store)
    for requested in (False, True):
        command = parse_command(dict(commandId=uuid4(), projectId=pid, type='canvas.applyVersion',
            expectedVersions=versions(before), payload={**payload, **({'restoreModel': True} if requested else {})}))
        receipt = history.execute(command, session=session, source='agent')
        if requested:
            assert receipt.status == 'applied'
            assert store.snapshot(pid).generationSpecs[-1].modelConfigId == UUID(original['id'])
        else:
            assert receipt.status == 'rejected' and receipt.issues[0].code == 'history_model_restore_required'
            assert store.snapshot(pid) == before


@pytest.mark.anyio
@pytest.mark.parametrize('restore_model', [False, True])
async def test_assistant_apply_image_version_keeps_its_source(project, monkeypatch, restore_model):
    from opendirector.agent import harness_generation
    from opendirector.integrations.providers import GeneratedArtifact
    from test_creation_generation_service import HARNESS_PROOF, verified_harness_request

    store, pid, session = project
    configs, submit = verified_harness_request(project, kind='image')

    async def environment(runtime):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': HARNESS_PROOF}

    async def generate(config, prompt, **kwargs):
        image = BytesIO()
        Image.new('RGB', (32, 32)).save(image, 'PNG')
        return GeneratedArtifact('png', image.getvalue())

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    runner = CreationGeneration(store, configs)
    try:
        receipt = await runner.execute(submit, session=session, active_harness='codex')
        assert receipt.status == 'accepted'
        job = await runner.wait_for_job(pid, receipt.jobIds[0])
        assert job.adopted
        spec, = store.snapshot(pid).generationSpecs
        assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
                    spec=spec.model_copy(update={'prompt': 'Current prompt'})).status == 'applied'
        before = store.snapshot(pid)
        command = parse_command(dict(commandId=uuid4(), projectId=pid, type='canvas.applyVersion',
            expectedVersions=versions(before), payload=dict(itemId=job.originItemId, asset=job.asset,
                                                            restoreModel=restore_model)))
        receipt = CreationHistory(store).execute(command, session=session, source='agent')
        assert receipt.status == 'applied'
        restored, = store.snapshot(pid).generationSpecs
        assert restored.prompt == job.inputSnapshot.spec.prompt
        assert restored.modelConfigId == spec.modelConfigId
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('verified_with_images', [False, True])
@pytest.mark.parametrize('source', ['ui', 'agent'])
async def test_text_version_keeps_verified_harness_after_model_input_change(project, monkeypatch, verified_with_images, source):
    from opendirector.agent import harness_generation
    from opendirector.integrations.providers import GeneratedArtifact
    from test_creation_generation_service import HARNESS_PROOF, verified_harness_request

    store, pid, session = project
    configs, submit = verified_harness_request(project)
    _, revision = configs.harness_for_verification('codex', 'agent')
    configs.mark_harness_verified('codex', 'agent', revision, HARNESS_PROOF,
                                 input_modalities=['text', 'image'] if verified_with_images else ['text'])
    input_modalities = ['text'] if verified_with_images else ['text', 'image']
    selected_model = 'fixture-selected-model'
    submit = submit.model_copy(update={'payload': submit.payload.model_copy(update={'harnessModelId': selected_model})})

    async def environment(runtime, *, model_id):
        assert (runtime, model_id) == ('codex', selected_model)
        return {'harnessModelId': model_id, 'inputModalities': input_modalities, 'verificationFingerprint': HARNESS_PROOF}

    async def generate(config, prompt, *, before_dispatch, **kwargs):
        await before_dispatch(reported_model=selected_model)
        return GeneratedArtifact('md', b'The historical scene')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    runner = CreationGeneration(store, configs)
    try:
        accepted = await runner.execute(submit, session=session, active_harness='codex')
        assert accepted.status == 'accepted', accepted
        job = await runner.wait_for_job(pid, accepted.jobIds[0])
        assert job.adopted
        spec, = store.snapshot(pid).generationSpecs
        assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
                    spec=spec.model_copy(update={'prompt': 'Current prompt'})).status == 'applied'
        before = store.snapshot(pid)
        command = parse_command(dict(commandId=uuid4(), projectId=pid, type='canvas.applyVersion',
            expectedVersions=versions(before), payload=dict(itemId=job.originItemId, asset=job.asset,
                                                            restoreModel=True if source == 'agent' else None)))
        receipt = CreationHistory(store).execute(command, session=session, source=source)
        assert receipt.status == 'applied', receipt
        after = store.snapshot(pid)
        restored, = after.generationSpecs
        assert restored.prompt == job.inputSnapshot.spec.prompt
        assert restored.modelConfigId == spec.modelConfigId
        follow_up = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=versions(after), payload=dict(specId=restored.id, originItemId=job.originItemId,
                expectedSpecRevision=restored.revision, harnessModelId=selected_model)))
        accepted = await runner.execute(follow_up, session=session, active_harness='codex')
        assert accepted.status == 'accepted', accepted
        regenerated = await runner.wait_for_job(pid, accepted.jobIds[0])
        assert regenerated.adopted and regenerated.inputSnapshot.model.modelConfigId == spec.modelConfigId
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_stopping_unknown_submission_unblocks_apply_without_discarding_results(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_stopping_unknown_submission_unblocks_apply_without_discarding_results(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_terminal_input_failure_does_not_block_apply(project)


async def check_stopping_unknown_submission_unblocks_apply_without_discarding_results(project):
    store, pid, session = project
    _, _, target, _, _, output, _ = await generated(project)

    class UnknownSubmission(Provider):
        async def generate(self, config, task, submitted):
            self.calls.append(task)
            raise GenerationError(GenerationFailure(category='submission_unknown', stage='submit',
                message='Unknown submission', suggestion='Check the provider'))

    provider = UnknownSubmission()
    runner, _ = runtime(project, provider)
    before = store.snapshot(pid)
    spec = before.generationSpecs[-1]
    submit = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=versions(before),
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    try:
        assert (await runner.execute(submit, session=session)).status == 'accepted'
        await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
        blocked = store.snapshot(pid).jobs[-1]
        assert blocked.recovery == 'review' and not blocked.resumeAllowed and not blocked.externalTaskId
        history = CreationHistory(store)
        assert history.node_versions(pid, target.id)['blockingJobIds'] == [blocked.id]
        assert apply(store, pid, session, target, output)[1].status == 'rejected'
        command = parse_command(dict(commandId=uuid4(), projectId=pid, type='job.cancel',
            expectedVersions=[ver('job', blocked)], payload=dict(jobId=blocked.id)))
        receipt = await runner.execute(command, session=session)
        assert receipt.status == 'applied'
        assert await runner.execute(command, session=session) == receipt
        assert history.node_versions(pid, target.id)['blockingJobIds'] == []
        assert apply(store, pid, session, target, output)[1].status == 'applied'
        after = store.snapshot(pid)
        assert after.jobs[:-1] == before.jobs
        assert after.jobs[-1].cancelRequested and after.jobs[-1].remoteCancellation == 'not_requested'
        assert after.jobs[-1].errorDetails == blocked.errorDetails
        assert after.jobs[-1].inputSnapshot == blocked.inputSnapshot
        assert after.results == before.results and after.assets == before.assets
        assert len(provider.calls) == 1
    finally:
        await runner.close()


async def check_terminal_input_failure_does_not_block_apply(project):
    store, pid, session = project
    _, _, target, _, _, output, _ = await generated(project)

    class RejectedInput(Provider):
        async def generate(self, config, task, submitted):
            self.calls.append(task)
            raise GenerationError(GenerationFailure(category='input', stage='submit',
                message='视频下载失败，请确认链接公开且可下载。', suggestion='请检查链接'))

    provider = RejectedInput()
    runner, _ = runtime(project, provider)
    before = store.snapshot(pid)
    spec = before.generationSpecs[-1]
    submit = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=versions(before),
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    try:
        assert (await runner.execute(submit, session=session)).status == 'accepted'
        await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
        failed = store.snapshot(pid).jobs[-1]
        assert failed.status == 'failed' and failed.recovery == 'review'
        assert failed.externalTaskId is None and not failed.resumeAllowed
        history = CreationHistory(store)
        assert history.node_versions(pid, target.id)['blockingJobIds'] == []
        assert apply(store, pid, session, target, output)[1].status == 'applied'
    finally:
        await runner.close()


def test_blocking_jobs_keep_in_flight_and_unknown_remote_work_only():
    from types import SimpleNamespace

    from opendirector.application.creation.creation_node_versions import blocking_version_jobs

    def job(job_id, **overrides):
        fields = dict(id=job_id, originItemId='item', status='failed', cancelRequested=False,
            recovery='review', externalTaskId=None, resumeAllowed=False,
            errorDetails=SimpleNamespace(category='input'),
            inputSnapshot=SimpleNamespace(spec=SimpleNamespace(id='another-spec')))
        fields.update(overrides)
        return SimpleNamespace(**fields)

    snapshot = SimpleNamespace(jobs=[
        job('queued', status='queued'),
        job('running', status='running'),
        job('input-failure'),
        job('download-failure', recovery='download', resumeAllowed=True),
        job('unknown', errorDetails=SimpleNamespace(category='submission_unknown')),
        job('remote', recovery='remote', externalTaskId='task-1'),
        job('stopped-unknown', errorDetails=SimpleNamespace(category='submission_unknown'),
            cancelRequested=True),
        job('foreign', originItemId='another-item'),
    ])
    item = SimpleNamespace(id='item',
        binding=SimpleNamespace(role='empty', objectRef=None, draftSpec=None))
    assert blocking_version_jobs(snapshot, item) == ['queued', 'running', 'unknown', 'remote']


@pytest.mark.anyio
async def test_full_apply_uses_actual_inputs_with_hidden_follow_sources_and_atomic_undo_redo(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_full_apply_uses_actual_inputs_with_hidden_follow_sources_and_atomic_undo_redo(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_pin_apply_uses_frozen_assets_and_rejects_tampering_without_partial_writes(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_pinned_history_retains_source_edges_and_does_not_rewrite_neighbors(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_follow_history_next_execution_uses_current_source_and_keeps_old_execution(project)


async def check_full_apply_uses_actual_inputs_with_hidden_follow_sources_and_atomic_undo_redo(project):
    store, pid, session = project
    source, original, target, spec, ref_id, output, _ = await generated(project)
    assert not CreationHistory(store).node_versions(pid, target.id)['versions'][0]['currentReferencesDiffer']
    frozen = deepcopy(store.snapshot(pid).jobs)
    assert send(store, pid, 'asset.writeText', session=session, versions=versions(store.snapshot(pid)), name='v2.md', text='New source', previousAsset=asset_ref(original)).status == 'applied'
    newer = store.snapshot(pid).assets[-1]
    assert send(store, pid, 'canvas.materialize', session=session, versions=versions(store.snapshot(pid)), itemId=source.id, asset=asset_ref(newer)).status == 'applied'
    assert send(store, pid, 'canvas.hide', session=session, versions=versions(store.snapshot(pid)), itemId=source.id).status == 'applied'
    assert send(store, pid, 'reference.remove', session=session, versions=versions(store.snapshot(pid)), referenceId=ref_id).status == 'applied'
    assert send(store, pid, 'generationSpec.setPrompt', session=session, versions=versions(store.snapshot(pid)), specId=spec.id, prompt='New draft').status == 'applied'
    before = store.snapshot(pid)
    assert CreationHistory(store).node_versions(pid, target.id)['versions'][0]['currentReferencesDiffer']
    command, receipt = apply(store, pid, session, target, output)
    assert receipt.status == 'applied', receipt
    assert store.execute(command, session=session) == receipt
    after = store.snapshot(pid)
    assert after.jobs == frozen
    assert after.generationSpecs[-1].promptContent == frozen[0].inputSnapshot.spec.promptContent
    assert resolved_inputs(after, spec.id)[0].asset.assetId == newer.id
    assert after.references[0].id == ref_id and after.references[0].active
    assert not after.canvasItems[0].visible
    assert send(store, pid, 'history.undo', session=session, versions=versions(after), targetCommandId=command.commandId).status == 'applied'
    undone = store.snapshot(pid)
    assert undone.generationSpecs[-1].prompt == before.generationSpecs[-1].prompt
    assert not undone.references[0].active
    assert send(store, pid, 'history.redo', session=session, versions=versions(undone), targetCommandId=command.commandId).status == 'applied'
    assert store.snapshot(pid).jobs == frozen


async def check_pin_apply_uses_frozen_assets_and_rejects_tampering_without_partial_writes(project):
    store, pid, session = project
    source, original, target, spec, _, output, _ = await generated(project)
    assert send(store, pid, 'asset.writeText', session=session, versions=versions(store.snapshot(pid)), name='v2.md', text='new', previousAsset=asset_ref(original)).status == 'applied'
    newer = store.snapshot(pid).assets[-1]
    assert send(store, pid, 'canvas.materialize', session=session, versions=versions(store.snapshot(pid)), itemId=source.id, asset=asset_ref(newer)).status == 'applied'
    _, receipt = apply(store, pid, session, target, output, 'pinned')
    assert receipt.status == 'applied', receipt
    state = store.snapshot(pid)
    assert state.references[0].binding == 'pinned'
    assert resolved_inputs(state, spec.id)[0].asset.assetId == original.id
    (project_dir(store, pid) / original.path).write_bytes(b'tampered')
    _, receipt = apply(store, pid, session, target, output, 'pinned')
    assert receipt.status == 'rejected'
    assert store.snapshot(pid) == state
    assert not CreationHistory(store).reference_catalog(pid)[0]['available']


@pytest.mark.anyio
async def test_missing_model_remains_evidence_and_foreign_stale_locked_versions_are_rejected(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_missing_model_remains_evidence_and_foreign_stale_locked_versions_are_rejected(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_restore_changes_outgoing_evidence_without_mutating_downstream(project)


async def check_missing_model_remains_evidence_and_foreign_stale_locked_versions_are_rejected(project):
    store, pid, session = project
    _, _, target, _, _, output, config = await generated(project)
    from opendirector.infrastructure.model_configs import ModelConfigs
    ModelConfigs(store.local.repository).delete(config['id'])
    history = CreationHistory(store)
    rows = history.node_versions(pid, target.id)['versions']
    assert rows[0]['inputSnapshot'] and rows[0]['modelAvailable'] is False
    _, receipt = apply(store, pid, session, target, output)
    assert receipt.status == 'applied', receipt
    assert store.snapshot(pid).generationSpecs[-1].modelConfigId is None
    assert store.snapshot(pid).jobs[0].inputSnapshot.model.modelConfigId is not None
    unrelated, foreign = text_material(project, title='Foreign')
    before = store.snapshot(pid)
    assert apply(store, pid, session, target, foreign)[1].status == 'rejected'
    assert apply(store, pid, session, target, output, expected=[ver('canvas_item', target)])[1].status == 'rejected'
    assert store.snapshot(pid) == before
    assert send(store, pid, 'canvas.update', session=session, versions=versions(before), itemId=target.id, locked=True).status == 'applied'
    before = store.snapshot(pid)
    assert apply(store, pid, session, target, output)[1].status == 'rejected'
    assert store.snapshot(pid) == before


def test_live_voice_connection_identity_keeps_pre_release_versions_available(project):
    store, _, _ = project
    runtime(project, Provider())
    from opendirector.application.creation.creation_node_versions import available_model
    from opendirector.domain.creation.models import ModelConfigPublic, ModelSnapshot
    from opendirector.domain.input_rules import input_rules
    from opendirector.infrastructure.model_configs import ModelConfigs
    config = ModelConfigs(store.local.repository).save(
        'audio', 'http://127.0.0.1:12345/v1', 'MOSS-TTS-Nano', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none')
    public = ModelConfigPublic.from_service(config, input_rules(config))
    snapshot = ModelSnapshot.model_validate(
        {name: value for name, value in public.model_dump().items() if name in ModelSnapshot.model_fields}
        | {'modelConfigId': public.id})
    live = snapshot.inputRules.voiceLibrary
    assert live.legacyConnectionId is not None
    released = snapshot.inputRules.model_copy(update={'voiceLibrary': live.model_copy(
        update={'connectionId': live.legacyConnectionId, 'legacyConnectionId': None})})
    assert available_model(store, snapshot.model_copy(update={'inputRules': released})) is not None
    changed = released.model_copy(update={'maxImages': released.maxImages + 1})
    assert available_model(store, snapshot.model_copy(update={'inputRules': changed})) is None


def test_manual_versions_query_hidden_family_and_apply_without_inventing_jobs(project):
    store, pid, session = project
    target, original = text_material(project)
    assert send(store, pid, 'asset.writeText', session=session, versions=versions(store.snapshot(pid)), name='v2.md', text='v2', previousAsset=asset_ref(original)).status == 'applied'
    newer = store.snapshot(pid).assets[-1]
    assert send(store, pid, 'canvas.materialize', session=session, versions=versions(store.snapshot(pid)), itemId=target.id, asset=asset_ref(newer)).status == 'applied'
    assert send(store, pid, 'canvas.hide', session=session, versions=versions(store.snapshot(pid)), itemId=target.id).status == 'applied'
    history = CreationHistory(store)
    rows = history.node_versions(pid, target.id)['versions']
    assert {row['asset'].id for row in rows} == {original.id, newer.id}
    assert all(row['inputSnapshot'] is None for row in rows)
    assert apply(store, pid, session, target, original)[1].status == 'applied'
    snapshot = store.snapshot(pid)
    assert snapshot.canvasItems[0].binding.objectRef.assetId == original.id
    assert not snapshot.canvasItems[0].visible and not snapshot.jobs
    catalog = history.reference_catalog(pid)
    assert next(row for row in catalog if row['id'] == str(original.id))['available']
    assert not next(row for row in catalog if row['id'] == str(newer.id))['available']


@pytest.mark.anyio
async def test_active_job_blocks_version_application_and_pin_subject_expansion_keeps_roles(project):
    from io import BytesIO
    from uuid import UUID

    from opendirector.application.library.creation_assets import CreationAssets
    from opendirector.infrastructure.model_configs import ModelConfigs
    from PIL import Image
    store, pid, session = project
    provider = Provider()
    runner, _ = runtime(project, provider)
    main, auxiliary = [], []
    image_bytes = b''
    for color, destination in [('red', main), ('blue', auxiliary)]:
        buffer = BytesIO()
        Image.new('RGB', (32, 32), color).save(buffer, 'PNG')
        image_bytes = buffer.getvalue()
        handle = uuid4()
        writer = CreationAssets(store).uploads.begin(pid, handle, session, 'subject.png', expected_kind='image')
        writer.write(image_bytes)
        writer.finish()
        assert send(store, pid, 'asset.import', session=session, uploadHandle=handle, name='subject.png', expectedKind='image').status == 'applied'
        destination.append(store.snapshot(pid).assets[-1])
    doc_id, source_id = uuid4(), uuid4()
    assert send(store, pid, 'creation.batch', session=session, operations=[
        dict(type='editor.create', payload=dict(document=dict(id=doc_id, projectId=pid, kind='subject', data=dict(main=asset_ref(main[0]), auxiliaries=[asset_ref(auxiliary[0])])))),
        dict(type='canvas.show', payload=dict(item=dict(id=source_id, projectId=pid, kind='subject', binding=dict(role='editor', objectRef=dict(id=doc_id, kind='subject')))))
    ]).status == 'applied'
    config = ModelConfigs(store.local.repository).save('image', 'http://127.0.0.1:12345/v1', 'test-image', '', connection_type='self_hosted', protocol='openai', auth_mode='none')
    target, spec = media(project, 'image')
    assert send(store, pid, 'generationSpec.update', session=session, versions=versions(store.snapshot(pid)), spec=spec.model_copy(update={'prompt': 'Image', 'modelConfigId': UUID(config['id'])})).status == 'applied'
    ref_id = uuid4()
    assert send(store, pid, 'reference.add', session=session, versions=versions(store.snapshot(pid)), reference=dict(id=ref_id, projectId=pid, targetSpecId=spec.id, source=dict(id=source_id), binding='follow_current')).status == 'applied'
    assert send(store, pid, 'generationSpec.setPrompt', session=session, versions=versions(store.snapshot(pid)), specId=spec.id, prompt='', promptContent=[dict(type='reference', referenceId=ref_id), dict(type='text', text=' image'), dict(type='reference', referenceId=ref_id)]).status == 'applied'
    async def generate(config, task, submitted):
        provider.started.set()
        await provider.finish.wait()
        return 'png', image_bytes
    provider.generate = generate
    spec = store.snapshot(pid).generationSpecs[-1]
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit', expectedVersions=versions(store.snapshot(pid)), payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    assert (await runner.execute(command, session=session)).status == 'accepted'
    provider.finish.set()
    await asyncio.wait_for(provider.started.wait(), 3)
    await asyncio.gather(*(j.future for j in list(runner.jobs.values())))
    output = store.snapshot(pid).assets[-1]
    frozen = store.snapshot(pid).jobs[0]
    assert frozen.status == 'succeeded'
    _, receipt = apply(store, pid, session, target, output, 'pinned')
    assert receipt.status == 'applied', receipt
    state = store.snapshot(pid)
    active = [r for r in state.references if r.active]
    assert {r.subjectRole for r in active} == {'main', 'auxiliary'}
    from opendirector.application.creation.creation_canvas import reference_evidence
    assert all(r.sourceVersion.id == source_id for r in active)
    assert all(reference_evidence(state, state.generationSpecs[-1], r) == 'used' for r in active)
    assert len(state.generationSpecs[-1].promptContent) == 5  # Both occurrences expand.
    assert state.jobs[0] == frozen
    # A second accepted task holds the node until its actual outcome is settled.
    provider.started.clear()
    provider.finish.clear()
    spec = state.generationSpecs[-1]
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit', expectedVersions=versions(state), payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
    assert (await runner.execute(command, session=session)).status == 'accepted'
    await asyncio.wait_for(provider.started.wait(), 3)
    before = store.snapshot(pid)
    assert apply(store, pid, session, target, output)[1].status == 'rejected'
    assert store.snapshot(pid) == before
    provider.finish.set()
    await asyncio.gather(*(j.future for j in list(runner.jobs.values())))
    await runner.close()


async def check_pinned_history_retains_source_edges_and_does_not_rewrite_neighbors(project):
    from opendirector.application.creation.creation_canvas import CreationCanvas, reference_evidence
    store, pid, session = project
    source, original, target, spec, ref_id, output, _ = await generated(project)
    assert send(store, pid, 'asset.writeText', session=session, versions=versions(store.snapshot(pid)), name='new.md', text='changed', previousAsset=asset_ref(original)).status == 'applied'
    newer = store.snapshot(pid).assets[-1]
    assert send(store, pid, 'canvas.materialize', session=session, versions=versions(store.snapshot(pid)), itemId=source.id, asset=asset_ref(newer)).status == 'applied'
    before = store.snapshot(pid)
    command, receipt = apply(store, pid, session, target, output, 'pinned')
    assert receipt.status == 'applied'
    state = store.snapshot(pid)
    pin = next(r for r in state.references if r.id == ref_id)
    assert pin.sourceVersion.id == source.id
    assert resolved_inputs(state, spec.id)[0].asset.assetId == original.id
    assert state.canvasItems[0] == before.canvasItems[0]
    assert state.jobs == before.jobs and state.results == before.results
    assert reference_evidence(state, state.generationSpecs[-1], pin) == 'pending'
    edge = next(e for e in CreationCanvas(store).projection(pid)['edges'] if e['referenceId'] == ref_id)
    assert edge['sourceItemId'] == source.id
    assert send(store, pid, 'canvas.hide', session=session, versions=versions(state), itemId=source.id).status == 'applied'
    assert resolved_inputs(store.snapshot(pid), spec.id)[0].asset.assetId == original.id
    assert apply(store, pid, session, source, original)[1].status == 'applied'
    state = store.snapshot(pid)
    assert reference_evidence(state, state.generationSpecs[-1], pin) == 'used'
    assert state.jobs == before.jobs


def test_version_counts_include_manual_history_but_not_layout_or_reapplication(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        check_version_counts_include_manual_history_but_not_layout_or_reapplication(project, monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        check_listing_scans_shared_records_without_copying_or_exposing_them(project, monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        check_listing_and_counts_load_history_once_and_recheck_changed_files(project, monkeypatch)


def check_version_counts_include_manual_history_but_not_layout_or_reapplication(project, monkeypatch):
    store, pid, session = project
    node, first = text_material(project)
    assert send(store, pid, 'asset.writeText', session=session, versions=versions(store.snapshot(pid)), name='two.md', text='two', previousAsset=asset_ref(first)).status == 'applied'
    second = store.snapshot(pid).assets[-1]
    assert send(store, pid, 'canvas.materialize', session=session, versions=versions(store.snapshot(pid)), itemId=node.id, asset=asset_ref(second)).status == 'applied'
    assert apply(store, pid, session, node, first)[1].status == 'applied'
    assert send(store, pid, 'canvas.hide', session=session, versions=versions(store.snapshot(pid)), itemId=node.id).status == 'applied'
    history = CreationHistory(store)
    from opendirector.application.library.creation_assets import CreationAssets
    monkeypatch.setattr(CreationAssets, 'open_media', lambda *args: pytest.fail('counts must not read media'))
    counts = history.version_counts(pid)
    assert counts['counts'][str(node.id)] == 2
    assert counts['eventCursor'] == store.snapshot(pid).eventCursor


async def check_restore_changes_outgoing_evidence_without_mutating_downstream(project):
    from opendirector.application.creation.creation_canvas import reference_evidence
    store, pid, session = project
    _, _, target, _, _, output, config = await generated(project)
    provider = Provider()
    runner, _ = runtime(project, provider)
    downstream, downstream_spec = configure(project, config)
    ref_id = uuid4()
    assert send(store, pid, 'reference.add', session=session, versions=versions(store.snapshot(pid)),
        reference=dict(id=ref_id, projectId=pid, targetSpecId=downstream_spec.id, binding='follow_current', source=dict(id=target.id))).status == 'applied'
    downstream_spec = store.snapshot(pid).generationSpecs[-1]
    provider.finish.set()
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=versions(store.snapshot(pid)), payload=dict(specId=downstream_spec.id,
        expectedSpecRevision=downstream_spec.revision, originItemId=downstream.id)))
    assert (await runner.execute(command, session=session)).status == 'accepted'
    await asyncio.wait_for(provider.started.wait(), 3)
    await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
    await runner.close()
    assert send(store, pid, 'asset.writeText', session=session, versions=versions(store.snapshot(pid)), name='edited.md', text='new local text', previousAsset=asset_ref(output)).status == 'applied'
    changed_asset = store.snapshot(pid).assets[-1]
    assert send(store, pid, 'canvas.materialize', session=session, versions=versions(store.snapshot(pid)), itemId=target.id, asset=asset_ref(changed_asset), discardGenerationDraft=True).status == 'applied'
    before = store.snapshot(pid)
    ref = next(ref for ref in before.references if ref.id == ref_id)
    spec = next(spec for spec in before.generationSpecs if spec.id == downstream_spec.id)
    assert reference_evidence(before, spec, ref) == 'pending'
    command, receipt = apply(store, pid, session, target, output, 'pinned')
    assert receipt.status == 'applied'
    after = store.snapshot(pid)
    assert next(item for item in after.canvasItems if item.id == downstream.id) == next(item for item in before.canvasItems if item.id == downstream.id)
    assert next(item for item in after.generationSpecs if item.id == spec.id) == spec
    assert next(item for item in after.references if item.id == ref_id) == ref
    assert after.jobs == before.jobs and after.results == before.results
    assert reference_evidence(after, spec, ref) == 'used'
    undo = send(store, pid, 'history.undo', session=session, versions=versions(after), targetCommandId=command.commandId)
    assert undo.status == 'applied', undo
    assert reference_evidence(store.snapshot(pid), spec, ref) == 'pending'

async def check_follow_history_next_execution_uses_current_source_and_keeps_old_execution(project):
    from opendirector.application.creation.creation_generation import CreationGeneration
    from opendirector.application.creation.creation_node_versions import current_references_differ
    from opendirector.infrastructure.model_configs import ModelConfigs
    store, pid, session = project
    source, original, target, spec, _, output, _ = await generated(project)
    old_job = store.snapshot(pid).jobs[0]
    # Presentation-only changes do not trigger a reference-content warning.
    moved = store.snapshot(pid).model_copy(update={'canvasItems': tuple(
        item.model_copy(update={'title': 'Renamed', 'revision': item.revision + 1}) if item.id == source.id else item
        for item in store.snapshot(pid).canvasItems)})
    assert not current_references_differ(moved, old_job.inputSnapshot)
    assert send(store, pid, 'asset.writeText', session=session, versions=versions(store.snapshot(pid)),
        name='new.md', text='Current canvas reference', previousAsset=asset_ref(original)).status == 'applied'
    newer = store.snapshot(pid).assets[-1]
    assert send(store, pid, 'canvas.materialize', session=session, versions=versions(store.snapshot(pid)),
        itemId=source.id, asset=asset_ref(newer)).status == 'applied'
    assert apply(store, pid, session, target, output)[1].status == 'applied'
    assert current_references_differ(store.snapshot(pid), old_job.inputSnapshot)
    assert store.snapshot(pid).jobs[0] == old_job
    provider = Provider()
    provider.finish.set()
    runner = CreationGeneration(store, ModelConfigs(store.local.repository), provider)
    try:
        current = next(value for value in store.snapshot(pid).generationSpecs if value.id == spec.id)
        command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
            expectedVersions=versions(store.snapshot(pid)),
            payload=dict(specId=spec.id, expectedSpecRevision=current.revision, originItemId=target.id)))
        assert (await runner.execute(command, session=session)).status == 'accepted'
        await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
        latest = store.snapshot(pid).jobs[-1]
        assert latest.status == 'succeeded'
        assert latest.inputSnapshot.references[0].asset.assetId == newer.id
        assert store.snapshot(pid).jobs[0] == old_job
        assert not current_references_differ(store.snapshot(pid), latest.inputSnapshot)
    finally:
        await runner.close()


def check_listing_scans_shared_records_without_copying_or_exposing_them(project, monkeypatch):
    store, pid, session = project
    node, first = text_material(project)
    assert send(store, pid, 'asset.writeText', session=session, versions=versions(store.snapshot(pid)),
        name='second.md', text='second', previousAsset=asset_ref(first)).status == 'applied'
    second = store.snapshot(pid).assets[-1]
    assert send(store, pid, 'canvas.materialize', session=session, versions=versions(store.snapshot(pid)),
        itemId=node.id, asset=asset_ref(second)).status == 'applied'
    before = [record.model_dump_json() for record in store.records(pid)]
    # history() deep-copies every commit; long projects took seconds per dialog open.
    monkeypatch.setattr(store, 'history', lambda *args: pytest.fail('listing must not copy every commit'))
    listing = CreationHistory(store).node_versions(pid, node.id)
    assert {row['asset'].id for row in listing['versions']} == {first.id, second.id}
    shared = store.records(pid)[0].snapshot
    shared_objects = {id(asset) for asset in shared.assets} | {id(item) for item in shared.canvasItems}
    assert id(listing['item']) not in shared_objects
    assert not {id(row['asset']) for row in listing['versions']} & shared_objects
    assert [record.model_dump_json() for record in store.records(pid)] == before


def check_listing_and_counts_load_history_once_and_recheck_changed_files(project, monkeypatch):
    store, pid, session = project
    node, first = text_material(project)
    assert send(store, pid, 'asset.writeText', session=session, versions=versions(store.snapshot(pid)),
        name='second.md', text='second', previousAsset=asset_ref(first)).status == 'applied'
    second = store.snapshot(pid).assets[-1]
    assert send(store, pid, 'canvas.materialize', session=session, versions=versions(store.snapshot(pid)),
        itemId=node.id, asset=asset_ref(second)).status == 'applied'
    history = CreationHistory(store)
    original = store._history_facts
    calls = []
    def read(*args):
        calls.append(1)
        return original(*args)
    monkeypatch.setattr(store, '_history_facts', read)
    monkeypatch.setattr(store, '_history', lambda *_: pytest.fail('version queries must not replay full snapshots'))
    listing = history.node_versions(pid, node.id)
    assert len(calls) == 1
    assert all(row['available'] for row in listing['versions'])
    calls.clear()
    history.version_counts(pid)
    assert len(calls) == 1
    # A warm verification cache cannot hide replacement or missing media.
    path = project_dir(store, pid) / first.path
    path.write_bytes(b'changed')
    calls.clear()
    listing = history.node_versions(pid, node.id)
    assert len(calls) == 1
    assert not next(row for row in listing['versions'] if row['asset'].id == first.id)['available']
    path.unlink()
    assert not next(row for row in history.node_versions(pid, node.id)['versions'] if row['asset'].id == first.id)['available']


# Creation workflow

# Acceptance: current/hidden sources, immutable provenance and independent history.


async def submit(runner, project, spec_id, origin=None, policy='if_current', *, batch_id=None, additional=False):
    store, pid, session = project
    current = store.snapshot(pid)
    spec = next(s for s in current.generationSpecs if s.id == spec_id)
    item = next((i for i in current.canvasItems if i.id == origin), None)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('generation_spec', spec), *([ver('canvas_item', item)] if item else [])],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=origin, adoptionPolicy=policy,
                     batchId=batch_id, showAdditionalResult=additional)))
    receipt = await runner.execute(command, session=session)
    assert receipt.status == 'accepted', receipt
    return command, receipt


async def drain(runner):
    await asyncio.wait_for(asyncio.gather(*(j.future for j in list(runner.jobs.values()))), 10)


class Images(Provider):
    async def generate(self, config, task, submitted):
        self.calls.append(task)
        output = BytesIO()
        Image.new('RGB', (32, 24), 'red' if len(self.calls) == 1 else 'blue').save(output, 'PNG')
        return 'png', output.getvalue()


@pytest.mark.anyio
async def test_full_hidden_reference_version_history_timeline_and_restart_loop(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_full_hidden_reference_version_history_timeline_and_restart_loop(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_never_shown_spec_executes_and_replay_does_not_create_a_display_owner(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_unknown_submission_is_never_automatically_repeated_on_recovery_or_restart(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_cancel_intent_is_durable_and_command_replay_cannot_restart_generation(project)


async def check_full_hidden_reference_version_history_timeline_and_restart_loop(project):
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = configs.save('image', 'http://127.0.0.1:12345/v1', 'test-image', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none')
    provider = Images()
    runner = CreationGeneration(store, configs, provider)
    source, a1 = text_material(project, 'A', 'first source version')
    target, spec = media(project, 'image', title='B')
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
        spec=spec.model_copy(update={'modelConfigId': UUID(config['id']), 'prompt': 'Draw using the source'})).status == 'applied'
    spec = store.snapshot(pid).generationSpecs[-1]
    reference_id = uuid4()
    assert send(store, pid, 'reference.add', session=session, versions=[ver('generation_spec', spec), ver('canvas_item', target)],
        reference=dict(id=reference_id, projectId=pid, targetSpecId=spec.id, binding='follow_current', source=dict(id=source.id))).status == 'applied'
    spec = store.snapshot(pid).generationSpecs[-1]
    assert send(store, pid, 'generationSpec.setPrompt', session=session, versions=[ver('generation_spec', spec)],
        specId=spec.id, prompt='Draw using ', promptContent=[
            dict(type='text', text='Draw using '), dict(type='reference', referenceId=reference_id)]).status == 'applied'
    first_command, _ = await submit(runner, project, spec.id, target.id)
    await drain(runner)
    snapshot = store.snapshot(pid)
    b1 = snapshot.results[-1]
    assert snapshot.jobs[-1].status == 'succeeded'
    assert snapshot.jobs[-1].inputSnapshot.references[0].asset.assetId == a1.id
    assert CreationCanvas(store).projection(pid)['edges'][0]['state'] == 'used'
    assert send(store, pid, 'canvas.hide', session=session, versions=[ver('canvas_item', source)], itemId=source.id).status == 'applied'
    assert send(store, pid, 'asset.writeText', session=session, versions=[ver('asset', a1)], name='A-v2.md',
        text='second source version', previousAsset=asset_ref(a1)).status == 'applied'
    a2 = store.snapshot(pid).assets[-1]
    hidden = store.snapshot(pid).canvasItems[0]
    assert send(store, pid, 'canvas.materialize', session=session, versions=[ver('canvas_item', hidden)], itemId=hidden.id, asset=asset_ref(a2)).status == 'applied'
    snapshot = store.snapshot(pid)
    assert resolved_inputs(snapshot, spec.id)[0].asset.assetId == a2.id
    assert snapshot.jobs[0].inputSnapshot.references[0].asset.assetId == a1.id
    assert CreationCanvas(store).projection(pid)['edges'][0]['state'] == 'pending'
    await submit(runner, project, spec.id, target.id)
    await drain(runner)
    snapshot = store.snapshot(pid)
    b2 = snapshot.results[-1]
    # Visibility is presentation only: the second job consumes the new A2
    # bytes while the first job's accepted A1 snapshot remains immutable.
    frozen = snapshot.jobs[-1].inputSnapshot
    assert len(frozen.references) == 1
    assert frozen.references[0].referenceId == reference_id
    assert frozen.references[0].asset == asset_ref(a2)
    assert frozen.spec.promptContent[-1].referenceId == reference_id
    assert frozen.spec.prompt == 'Draw using @A'
    assert provider.calls[-1]['referenceIds'] == [str(a2.id)]
    assert snapshot.jobs[0].inputSnapshot.references[0].asset == asset_ref(a1)
    assert snapshot.jobs[-1].execution.size == '1024x1024'
    timeline_id, timeline_item = uuid4(), uuid4()
    timeline = dict(id=timeline_id, projectId=pid, kind='timeline', data=dict(fps=30, width=1920, height=1080,
        tracks=[dict(id='visual', kind='visual', title='Visual', clips=[dict(id='clip', inPoint=0, outPoint=2,
            resource=dict(asset=b2.asset, title='B-v2'))])]))
    assert send(store, pid, 'creation.batch', session=session, operations=[dict(type='editor.create', payload=dict(document=timeline)),
        dict(type='canvas.show', payload=dict(item=dict(id=timeline_item, projectId=pid, kind='timeline', binding=dict(role='editor', objectRef=dict(id=timeline_id, kind='timeline')))))]).status == 'applied'
    current = store.snapshot(pid).generationSpecs[-1]
    assert send(store, pid, 'result.select', session=session, versions=[ver('generation_spec', current)], specId=spec.id, resultId=b1.id).status == 'applied'
    snapshot = store.snapshot(pid)
    assert snapshot.generationSpecs[-1].currentResultId == b1.id
    assert snapshot.editorDocuments[-1].data.tracks[0].clips[0].resource.asset == b2.asset
    history = CreationHistory(store)
    versions = history.versions(pid, spec.id)
    assert len(versions['results']) == 2
    assert any(v['configurationCommandId'] == first_command.commandId for v in versions['results'])
    current = store.snapshot(pid)
    expected = [ver('generation_spec', current.generationSpecs[-1]), *[ver('reference', r) for r in current.references]]
    assert send(store, pid, 'generationSpec.restore', session=session, versions=expected, specId=spec.id,
        commandId=first_command.commandId, referencePolicy='pinned').status == 'applied'
    snapshot = store.snapshot(pid)
    assert resolved_inputs(snapshot, spec.id)[0].asset.assetId == a1.id
    assert snapshot.generationSpecs[-1].currentResultId == b1.id  # Config restoration did not choose a result.
    hidden = snapshot.canvasItems[0]
    assert send(store, pid, 'canvas.show', session=session, versions=[ver('canvas_item', hidden)], item=hidden).status == 'applied'
    assert len(store.snapshot(pid).canvasItems) == 3
    assert not history.delete_preview(pid, [a1.id], True)['canDelete']
    assert not history.delete_preview(pid, [b2.asset.assetId], True)['canDelete']
    before = store.snapshot(pid)
    await runner.close()
    reopened = CreationProjects(LocalProjects(store.local.repository))
    assert reopened.snapshot(pid) == before
    cursors = [event.cursor for event in reopened.changes(pid, after=0, limit=200)['events']]
    assert cursors == list(range(1, before.eventCursor + 1))
    directory = project_dir(store, pid)
    assert not (directory / 'canvas.json').exists()
    assert not (directory / 'opendirector-canvas.json').exists()
    assert not (directory / 'tasks').exists()


@pytest.mark.anyio
async def test_result_registration_rechecks_concurrent_edit_without_resubmitting_provider(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        await check_result_registration_rechecks_concurrent_edit_without_resubmitting_provider(project, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_complete_bytes_recover_locally_after_registration_failure_without_provider_resubmit(project)


async def check_result_registration_rechecks_concurrent_edit_without_resubmitting_provider(project, monkeypatch):
    store, pid, session = project
    provider = Provider(); provider.finish.set()
    runner, config = runtime(project, provider)
    item, spec = configure(project, config)
    register = runner.assets.register
    registrations = []
    def concurrent_edit(command, **kwargs):
        registrations.append(command.commandId)
        if len(registrations) == 1:
            current = store.snapshot(pid).generationSpecs[-1]
            assert send(store, pid, 'generationSpec.update', session=session,
                versions=[ver('generation_spec', current)],
                spec=current.model_copy(update={'prompt': 'Concurrent user intent'})).status == 'applied'
        return register(command, **kwargs)
    monkeypatch.setattr(runner.assets, 'register', concurrent_edit)
    await submit(runner, project, spec.id, item.id)
    await drain(runner)
    final = store.snapshot(pid)
    assert final.jobs[0].status == 'succeeded'
    assert not final.jobs[0].adopted
    assert final.generationSpecs[0].prompt == 'Concurrent user intent'
    assert final.generationSpecs[0].currentResultId is None
    assert len(final.assets) == len(final.results) == len(provider.calls) == 1
    assert len(registrations) == 2 and registrations[0] != registrations[1]
    assert len(final.canvasItems) == 1
    await runner.close()


async def check_never_shown_spec_executes_and_replay_does_not_create_a_display_owner(project):
    store, pid, session = project
    provider = Provider(); provider.finish.set()
    runner, config = runtime(project, provider)
    spec_id = uuid4()
    assert send(store, pid, 'generationSpec.create', session=session,
        spec=dict(id=spec_id, projectId=pid, kind='text', modelConfigId=config['id'], prompt='Independent business object', parameters=dict(maxTokens=256, thinking='high'))).status == 'applied'
    command, receipt = await submit(runner, project, spec_id)
    await drain(runner)
    snapshot = store.snapshot(pid)
    assert not snapshot.canvasItems
    assert snapshot.jobs[0].status == 'succeeded'
    assert snapshot.jobs[0].execution.maxTokens == 256
    assert snapshot.jobs[0].execution.thinking == 'high'
    listing = CreationHistory(store).asset_list(pid)
    assert len(listing['items']) == 1 and listing['items'][0]['specId'] == spec_id
    assert not listing['items'][0]['owners']
    assert await runner.execute(command, session=session) == receipt
    assert len(provider.calls) == 1
    await runner.close()


async def check_unknown_submission_is_never_automatically_repeated_on_recovery_or_restart(project):
    class Unknown(Provider):
        async def generate(self, config, task, submitted):
            self.calls.append(task)
            raise transport_failure('submit')
    store, pid, session = project
    provider = Unknown()
    runner, config = runtime(project, provider)
    item, spec = configure(project, config)
    _, receipt = await submit(runner, project, spec.id, item.id)
    await drain(runner)
    job = store.snapshot(pid).jobs[0]
    assert job.errorDetails.category == 'submission_unknown'
    assert job.recovery == 'review' and not job.resumeAllowed
    await runner.recover(str(pid), str(job.id))
    await runner.close()
    second = CreationGeneration(store, runner.configs, provider)
    await second.start()
    assert len(provider.calls) == 1
    assert not store.snapshot(pid).results
    await second.close()


async def check_cancel_intent_is_durable_and_command_replay_cannot_restart_generation(project):
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    item, spec = configure(project, config)
    original, accepted = await submit(runner, project, spec.id, item.id)
    await asyncio.wait_for(provider.started.wait(), 3)
    job = store.snapshot(pid).jobs[0]
    cancel = parse_command(dict(commandId=uuid4(), projectId=pid, type='job.cancel',
        expectedVersions=[ver('job', job)], payload=dict(jobId=job.id)))
    receipt = await runner.execute(cancel, session=session)
    assert receipt.status == 'applied'
    stopped = store.snapshot(pid).jobs[0]
    assert stopped.cancelRequested and stopped.status == 'cancelled'
    assert await runner.execute(cancel, session=session) == receipt
    assert await runner.execute(original, session=session) == accepted
    assert len(provider.calls) == 1
    assert not store.snapshot(pid).results
    await runner.close()


async def check_complete_bytes_recover_locally_after_registration_failure_without_provider_resubmit(project):
    store, pid, session = project
    provider = Provider(); provider.finish.set()
    runner, config = runtime(project, provider)
    item, spec = configure(project, config)
    def fail_registration(*args):
        raise OSError('Injected registration failure after complete bytes')
    runner._commit_output = fail_registration
    _, receipt = await submit(runner, project, spec.id, item.id)
    await drain(runner)
    failed = store.snapshot(pid).jobs[0]
    assert failed.recovery == 'local' and failed.resumeAllowed
    await runner.close()
    reopened = CreationProjects(LocalProjects(store.local.repository))
    second = CreationGeneration(reopened, runner.configs, provider)
    await second.start()
    await drain(second)
    done = reopened.snapshot(pid)
    assert done.jobs[0].status == 'succeeded', done.jobs[0]
    assert done.jobs[0].id == receipt.jobIds[0]
    assert len(done.assets) == len(done.results) == len(provider.calls) == 1
    await second.close()


@pytest.mark.anyio
async def test_interrupted_remote_video_resumes_original_external_id_after_restart(project, tmp_path):
    import shutil
    import subprocess
    if not shutil.which('ffmpeg'):
        pytest.skip('Real output inspection needs ffmpeg fixture generation')
    video = tmp_path / 'provider.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=blue:s=32x24:r=24',
                    '-t', '1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(video)], check=True)
    class Remote(Provider):
        paid = 0
        async def generate(self, config, task, submitted):
            self.calls.append(task)
            if not task['externalTaskId']:
                self.paid += 1
                await submitted('original-provider-task')
                raise transport_failure('poll')
            assert task['externalTaskId'] == 'original-provider-task'
            return 'mp4', video.read_bytes()
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = configs.save('video', 'http://127.0.0.1:12345/v1', 'MiniMax-H3', '', connection_type='self_hosted', protocol='vllm_omni', auth_mode='none')
    provider = Remote()
    runner = CreationGeneration(store, configs, provider)
    item, spec = media(project, 'video')
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
        spec=spec.model_copy(update={'modelConfigId': UUID(config['id']), 'prompt': 'A blue scene'})).status == 'applied'
    await submit(runner, project, spec.id, item.id)
    await drain(runner)
    interrupted = store.snapshot(pid).jobs[0]
    assert interrupted.status == 'interrupted' and interrupted.externalTaskId == 'original-provider-task'
    assert interrupted.recovery == 'remote' and interrupted.resumeAllowed
    await runner.close()
    reopened = CreationProjects(LocalProjects(store.local.repository))
    second = CreationGeneration(reopened, configs, provider)
    await second.start()
    await drain(second)
    final = reopened.snapshot(pid)
    assert final.jobs[0].status == 'succeeded', final.jobs[0]
    assert final.jobs[0].id == interrupted.id
    assert provider.paid == 1 and len(provider.calls) == 2
    assert final.assets[0].metadata.width == 32
    assert not (project_dir(store, pid) / 'tasks').exists()
    await second.close()


@pytest.mark.anyio
async def test_real_agent_adapter_uses_frozen_reference_names_and_ignores_presentation_only_changes(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_real_agent_adapter_uses_frozen_reference_names_and_ignores_presentation_only_changes(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_text_agent_preserves_manual_versions_and_new_handwriting_requires_explicit_result_selection(project)


async def check_real_agent_adapter_uses_frozen_reference_names_and_ignores_presentation_only_changes(project):
    import json

    import httpx
    from opendirector.integrations.providers import GenerationProviders
    store, pid, session = project
    runner, config = runtime(project, Provider())
    captured = []
    def service(request):
        captured.append(json.loads(request.content))
        content = ('data: {"choices":[{"delta":{"content":"An actual adapter result"},"finish_reason":null}]}\n\n'
                   'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                   'data: [DONE]\n\n')
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=content)
    runner.provider = GenerationProviders(runner.store, transport=httpx.MockTransport(service))
    source, asset = text_material(project, title='A', text='Original source body')
    target, spec = configure(project, config)
    ref_id = uuid4()
    assert send(store, pid, 'reference.add', session=session, versions=[ver('canvas_item', target), ver('generation_spec', spec)],
        reference=dict(id=ref_id, projectId=pid, targetSpecId=spec.id, binding='follow_current', source=dict(id=source.id))).status == 'applied'
    spec = store.snapshot(pid).generationSpecs[-1]
    assert send(store, pid, 'generationSpec.setPrompt', session=session, versions=[ver('generation_spec', spec)], specId=spec.id,
        prompt='Use @A', promptContent=[dict(type='text', text='Use '), dict(type='reference', referenceId=ref_id)]).status == 'applied'
    async with AsyncExitStack() as slots:
        scheduler = runner.projects.execution
        for _ in range(scheduler.ceiling):
            await slots.enter_async_context(scheduler.cloud_slot(config['url'].rstrip('/')))
        await submit(runner, project, spec.id, target.id)
        assert send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', source)], itemId=source.id, title='Renamed node').status == 'applied'
        assert send(store, pid, 'asset.updateMetadata', session=session, versions=[ver('asset', asset)], assetId=asset.id, name='Renamed-file.md').status == 'applied'
    await drain(runner)
    snapshot = store.snapshot(pid)
    assert snapshot.jobs[0].status == 'succeeded', snapshot.jobs[0]
    assert snapshot.jobs[0].adopted
    assert len(captured) == 1
    actual = json.dumps(captured[0]['messages'], ensure_ascii=False)
    assert 'Original source body' in actual and 'A.md' in actual
    assert 'Renamed' not in actual
    assert CreationCanvas(store).projection(pid)['edges'][0]['state'] == 'used'
    await runner.close()


@pytest.mark.anyio
async def test_two_runtime_owners_cannot_submit_the_same_durable_job_twice(project):
    store, pid, session = project
    provider = Provider()
    first, config = runtime(project, provider)
    item, spec = configure(project, config)
    _, receipt = await submit(first, project, spec.id, item.id)
    await asyncio.wait_for(provider.started.wait(), 3)
    second = CreationGeneration(CreationProjects(LocalProjects(store.local.repository)), first.configs,
        provider)
    await second.recover(str(pid), str(receipt.jobIds[0]))
    await drain(second)
    assert len(provider.calls) == 1
    provider.finish.set()
    await drain(first)
    assert store.snapshot(pid).jobs[0].status == 'succeeded'
    await first.close(); await second.close()


async def check_text_agent_preserves_manual_versions_and_new_handwriting_requires_explicit_result_selection(project):
    from opendirector.application.creation.creation_canvas import current_asset
    store, pid, session = project
    provider = Provider()
    runner, config = runtime(project, provider)
    item, original = text_material(project, title='Handwritten', text='Original handwritten body')
    spec_id = uuid4()
    assert send(store, pid, 'generationSpec.create', session=session,
        spec=dict(id=spec_id, projectId=pid, kind='text', modelConfigId=config['id'], prompt='Write an alternative')).status == 'applied'
    spec = store.snapshot(pid).generationSpecs[-1]
    assert send(store, pid, 'canvas.configure', session=session, versions=[ver('canvas_item', item), ver('generation_spec', spec)],
        itemId=item.id, specId=spec_id, preserveMaterial=True).status == 'applied'
    snapshot = store.snapshot(pid)
    assert current_asset(snapshot, snapshot.canvasItems[0]).id == original.id
    await submit(runner, project, spec_id, item.id)
    await asyncio.wait_for(provider.started.wait(), 3)
    assert send(store, pid, 'asset.writeText', session=session, versions=[ver('asset', original)],
        name='New-handwriting.md', text='My edit made while the model was running', previousAsset=asset_ref(original)).status == 'applied'
    current = store.snapshot(pid)
    edited = current.assets[-1]
    assert send(store, pid, 'canvas.materialize', session=session, versions=[ver('canvas_item', current.canvasItems[0])],
        itemId=item.id, asset=asset_ref(edited), discardGenerationDraft=True).status == 'applied'
    provider.finish.set()
    await drain(runner)
    snapshot = store.snapshot(pid)
    assert snapshot.jobs[0].status == 'succeeded' and not snapshot.jobs[0].adopted
    assert current_asset(snapshot, snapshot.canvasItems[0]).id == edited.id
    assert snapshot.generationSpecs[-1].currentResultId is None
    result = snapshot.results[0]
    assert send(store, pid, 'result.select', session=session,
        versions=[ver('generation_spec', snapshot.generationSpecs[-1]), ver('canvas_item', snapshot.canvasItems[0])],
        specId=spec_id, resultId=result.id).status == 'applied'
    snapshot = store.snapshot(pid)
    assert current_asset(snapshot, snapshot.canvasItems[0]).id == result.asset.assetId
    assert len(snapshot.assets) == 3
    assert (project_dir(store, pid) / original.path).read_text() == 'Original handwritten body'
    await runner.close()


@pytest.mark.anyio
async def test_batch_results_are_presented_without_execution_nodes_and_hidden_batches_do_not_pop_up(tmp_path_factory):
    for hide_origin in [False, True]:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        await check_batch_results_are_presented_without_execution_nodes_and_hidden_batches_do_not_pop_up(project, hide_origin)


async def check_batch_results_are_presented_without_execution_nodes_and_hidden_batches_do_not_pop_up(project, hide_origin):
    class HeldImages(Images):
        async def generate(self, config, task, submitted):
            self.started.set()
            await self.finish.wait()
            return await super().generate(config, task, submitted)
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = configs.save('image', 'http://127.0.0.1:12345/v1', 'test-image', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none')
    provider = HeldImages()
    runner = CreationGeneration(store, configs, provider)
    item, spec = media(project, 'image')
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
        spec=spec.model_copy(update={'modelConfigId': UUID(config['id']), 'prompt': 'A batch of images'})).status == 'applied'
    batch_id = uuid4()
    await submit(runner, project, spec.id, item.id, batch_id=batch_id)
    additional, receipt = await submit(runner, project, spec.id, item.id, 'candidate_only', batch_id=batch_id, additional=True)
    await asyncio.wait_for(provider.started.wait(), 3)
    if hide_origin:
        origin = store.snapshot(pid).canvasItems[0]
        assert send(store, pid, 'canvas.hide', session=session, versions=[ver('canvas_item', origin)], itemId=origin.id).status == 'applied'
    provider.finish.set()
    await drain(runner)
    snapshot = store.snapshot(pid)
    assert len(snapshot.assets) == len(snapshot.results) == len(snapshot.jobs) == 2, [(j.status, j.phase, j.errorDetails) for j in snapshot.jobs]
    assert len(snapshot.generationSpecs) == 1
    assert len(snapshot.canvasItems) == (1 if hide_origin else 2)
    assert snapshot.canvasItems[0].width / snapshot.canvasItems[0].height == pytest.approx(4 / 3)
    assert max(snapshot.canvasItems[0].width, snapshot.canvasItems[0].height) == max(item.width, item.height)
    if not hide_origin:
        assert snapshot.canvasItems[1].binding.role == 'material'
        assert snapshot.canvasItems[1].width / snapshot.canvasItems[1].height == pytest.approx(4 / 3)
    else:
        assert not snapshot.canvasItems[0].visible
    assert await runner.execute(additional, session=session) == receipt
    assert len(store.snapshot(pid).canvasItems) == len(snapshot.canvasItems)
    assert len(provider.calls) == 2
    await runner.close()


@pytest.mark.anyio
async def test_batch_video_candidates_stay_in_node_history_and_are_applicable(project, monkeypatch):
    import shutil
    import subprocess
    if not (shutil.which('ffmpeg') and shutil.which('ffprobe')):
        pytest.skip('Real output inspection needs FFmpeg')
    clip = subprocess.check_output([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=32x24:r=24',
        '-t', '1', '-c:v', 'libx264', '-threads', '1', '-pix_fmt', 'yuv420p',
        '-movflags', 'frag_keyframe+empty_moov', '-f', 'mp4', 'pipe:1',
    ])

    class Videos(Provider):
        async def generate(self, config, task, submitted):
            self.started.set()
            await self.finish.wait()
            return 'mp4', clip

    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = configs.save('video', 'http://127.0.0.1:12345/v1', 'MiniMax-H3', '',
                          connection_type='self_hosted', protocol='vllm_omni', auth_mode='none')
    provider = Videos()
    runner = CreationGeneration(store, configs, provider)
    item, spec = media(project, 'video')
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
        spec=spec.model_copy(update={'modelConfigId': UUID(config['id']), 'prompt': 'A blue scene'})).status == 'applied'
    source, source_asset = text_material(project, 'Video reference', 'Keep this reference')
    configured = next(value for value in store.snapshot(pid).generationSpecs if value.id == spec.id)
    reference_id = uuid4()
    assert send(store, pid, 'reference.add', session=session,
                versions=[ver('generation_spec', configured), ver('canvas_item', item)],
                reference=dict(id=reference_id, projectId=pid, targetSpecId=spec.id,
                               binding='follow_current', source=dict(id=source.id))).status == 'applied'
    assert send(store, pid, 'generationSpec.setPrompt', session=session,
                versions=[ver('generation_spec', next(value for value in store.snapshot(pid).generationSpecs if value.id == spec.id))],
                specId=spec.id, prompt='A blue scene ', promptContent=[dict(type='text', text='A blue scene '),
                                       dict(type='reference', referenceId=reference_id)]).status == 'applied'
    batch_id = uuid4()
    _, primary = await submit(runner, project, spec.id, item.id, batch_id=batch_id)
    await asyncio.wait_for(provider.started.wait(), 3)
    _, candidate = await submit(runner, project, spec.id, item.id, 'candidate_only', batch_id=batch_id, additional=True)
    provider.finish.set()
    await drain(runner)
    await runner.close()

    snapshot = store.snapshot(pid)
    assert len(snapshot.canvasItems) == 2
    assert len(snapshot.assets) == 3 and len(snapshot.results) == len(snapshot.jobs) == 2
    assert all(job.status == 'succeeded' and job.batchId == batch_id for job in snapshot.jobs)
    adopted, alternate = (next(result for result in snapshot.results if result.jobId == receipt.jobIds[0])
                          for receipt in (primary, candidate))
    monkeypatch.setattr(store, '_history', lambda *_: pytest.fail('video comparison and apply need only compact history'))
    history = CreationHistory(store)
    listing = history.node_versions(pid, item.id)
    assert listing['currentAssetId'] == adopted.asset.assetId
    assert {row['asset'].id for row in listing['versions']} == {adopted.asset.assetId, alternate.asset.assetId}
    assert history.version_counts(pid)['counts'][str(item.id)] == 2
    assert send(store, pid, 'canvas.applyVersion', session=session, versions=listing['expectedVersions'],
                itemId=item.id, asset=alternate.asset, referencePolicy='follow_current').status == 'applied'
    after = store.snapshot(pid)
    assert after.generationSpecs[0].currentResultId == alternate.id
    assert after.jobs == snapshot.jobs and after.results == snapshot.results
    assert len(after.canvasItems) == 2

    output_id = uuid4()
    current_item = next(node for node in after.canvasItems if node.id == item.id)
    exported_asset = next(asset for asset in after.assets if asset.id == adopted.asset.assetId)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='canvas.exportVersion',
        expectedVersions=[ver('canvas_item', current_item), ver('asset', exported_asset)],
        payload=dict(itemId=item.id, asset=adopted.asset, outputId=output_id, position=dict(x=520, y=160))))
    receipt = store.execute(command, session=session)
    assert receipt.status == 'applied', receipt
    assert store.execute(command, session=session) == receipt
    exported = store.snapshot(pid)
    node = next(node for node in exported.canvasItems if node.id == output_id)
    assert node.kind == 'video' and node.binding.role == 'generation'
    assert node.binding.materialOverride == adopted.asset
    copied = next(value for value in exported.generationSpecs if value.id == node.binding.objectRef.id)
    assert copied.id != spec.id and copied.modelConfigId == UUID(config['id'])
    assert copied.currentResultId is None
    pinned, = (ref for ref in exported.references if ref.targetSpecId == copied.id and ref.active)
    assert pinned.binding == 'pinned'
    assert pinned.sourceVersion.id == source.id and pinned.source.assetId == source_asset.id
    assert copied.promptContent[-1].referenceId == pinned.id != reference_id
    edges = CreationCanvas(store).reference_edges(pid, exported)
    assert any(edge['sourceItemId'] == source.id and edge['targetSpecId'] == copied.id for edge in edges)
    assert history.node_versions(pid, output_id)['versions'][0]['inputSnapshot'] is not None
    assert tuple(value for value in exported.generationSpecs if value.id != copied.id) == after.generationSpecs
    assert exported.jobs == after.jobs and exported.results == after.results


def test_apply_original_link_after_material_change_preserves_identity(project, tmp_path):
    from hashlib import sha256
    from PIL import Image
    from opendirector.application.library.creation_assets import CreationAssets
    from opendirector.infrastructure.linked_bindings import MediaBindings
    from test_creation_canvas_service import image_material

    store, pid, session = project
    bindings = store.media_bindings = MediaBindings(store, tmp_path / 'profile')
    source = tmp_path / 'original.png'
    Image.new('RGB', (32, 24), 'red').save(source)
    kind, metadata, signature = bindings.probe(source)
    record = bindings.verified_record(kind=kind, metadata=metadata,
        fingerprint='sha256:' + sha256(source.read_bytes()).hexdigest())
    cmd = parse_command(dict(type='asset.import', projectId=pid, commandId=uuid4(),
                             payload=dict(uploadHandle=uuid4(), name=source.name, expectedKind=kind)))
    with bindings.registration(cmd, record, source):
        assert CreationAssets(store).register_linked(cmd, record, session=session).status == 'applied'
        assert bindings.activate(pid, cmd.commandId, verified_signature=signature)
    original, = store.snapshot(pid).assets
    assert send(store, pid, 'canvas.show', session=session, item=dict(id=uuid4(), projectId=pid, kind='image',
        binding=dict(role='material', objectRef=asset_ref(original)))).status == 'applied'
    target, = store.snapshot(pid).canvasItems
    _, newer = image_material(project, 'Newer')
    assert send(store, pid, 'canvas.materialize', session=session, versions=versions(store.snapshot(pid)),
                itemId=target.id, asset=asset_ref(newer)).status == 'applied'
    moved = source.rename(tmp_path / 'moved.png')
    assert apply(store, pid, session, target, original)[1].status == 'rejected'
    assert store.snapshot(pid).canvasItems[0].binding.objectRef.assetId == newer.id
    moved.rename(source)
    assert apply(store, pid, session, target, original)[1].status == 'applied'
    assert store.snapshot(pid).canvasItems[0].binding.objectRef.assetId == original.id

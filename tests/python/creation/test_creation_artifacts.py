from test_creation_canvas_service import make_project_case
import asyncio
import json
import os
import runpy
import shutil
import subprocess
import sys
import wave
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import pytest
from fastapi.testclient import TestClient
from opendirector.application.creation.creation_artifacts import publish_artifact
from opendirector.application.creation.creation_canvas import CreationCanvas, asset_ref
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.application.creation.creation_history import CreationHistory
from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.domain.creation.assets import AssetProvenance
from opendirector.domain.creation.commands import JobStatusQuery, parse_command
from opendirector.domain.creation.models import ModelSnapshot
from opendirector.domain.creation.project import ProjectSnapshot
from opendirector.domain.library.assets import MAX_ASSET_BYTES
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.generation_results import GenerationResults
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.installation import builtin_skills
from opendirector.integrations.providers import GeneratedArtifact, GenerationProviders
from opendirector.ports.gateway import gateway
from opendirector_api.localization import localized_error_for_language
from opendirector_api.main import create_app
from PIL import Image
from test_creation_canvas_service import media, project, send, ver
from test_creation_generation_service import Provider, anyio_backend
from test_pipeline import StubProvider, _make_runtime

# Creation artifacts

# Execution files become real project assets through ordinary command receipts.


def make_publication_case(tmp_path):
    projects = CreationProjects(LocalProjects(tmp_path))
    project_id, session = uuid4(), str(uuid4())
    projects.execute(parse_command({'type': 'project.create', 'projectId': project_id,
        'commandId': uuid4(), 'payload': {'name': 'Artifact tests'}}))
    projects.open(project_id, session)
    work = tmp_path / 'execution'
    work.mkdir()
    provenance = AssetProvenance(source='agent_written', agentRunId=uuid4(),
        modelSnapshot=ModelSnapshot(modelConfigId=uuid4(), kind='agent', modelId='test-model',
            url='http://localhost:1/v1', protocol='openai', connectionType='self_hosted'))
    return CreationAssets(projects), project_id, session, work, provenance


@pytest.fixture
def publication(tmp_path):
    return make_publication_case(tmp_path)


def command(publication, path, *, command_id=None, name=None, sources=(), **canvas_source):
    _, project_id, _, _, _ = publication
    return parse_command({'type': 'artifact.publish', 'projectId': project_id,
        'commandId': command_id or uuid4(), 'payload': {'path': path,
            'name': name or Path(path).name, 'sources': list(sources), **canvas_source}})


def publish(publication, value):
    assets, _, session, work, provenance = publication
    return publish_artifact(assets, value, execution_directory=work, session=session,
        provenance=provenance)


@pytest.mark.cpu
def test_publish_replay_conflict_and_command_history(publication):
    assets, project_id, _, work, provenance = publication
    output = work / 'plan.md'
    output.write_text('Original plan')
    value = command(publication, 'plan.md')
    first = publish(publication, value)
    assert first.status == 'applied'
    asset = assets.get(project_id, first.changed[0].id)
    assert asset.provenance == provenance
    assert asset.metadata.mimeType == 'text/markdown'
    assert output.read_text() == 'Original plan'
    output.write_text('Changed after publication')
    assert publish(publication, value) == first
    output.unlink()
    assert publish(publication, value) == first
    with pytest.raises(ProjectError, match='不同输入'):
        publish(publication, command(publication, 'other.md', command_id=value.commandId))
    with assets.projects.local.transaction() as db:
        _, _, records = assets.projects._load(db, project_id)
    record = next(record for record in records if record.command.commandId == value.commandId)
    assert record.command.type == 'artifact.publish'
    assert len(assets.projects.snapshot(project_id).assets) == 1


@pytest.mark.cpu
def test_shared_import_rules_and_source_identity(tmp_path_factory):
    for kind in ['image', 'audio', 'file']:
        tmp_path = tmp_path_factory.mktemp('case')
        publication = make_publication_case(tmp_path)
        check_shared_import_rules_and_source_identity(publication, kind)


def check_shared_import_rules_and_source_identity(publication, kind):
    assets, project_id, _, work, _ = publication
    (work / 'source.md').write_text('source')
    source_receipt = publish(publication, command(publication, 'source.md'))
    source = assets.get(project_id, source_receipt.changed[0].id)
    if kind == 'image':
        path = work / 'frame.png'
        Image.new('RGB', (13, 7), 'purple').save(path)
    elif kind == 'audio':
        path = work / 'sound.wav'
        with wave.open(str(path), 'wb') as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(b'\0\0' * 800)
    else:
        path = work / 'report.html'
        path.write_text('<html>Report</html>')
    receipt = publish(publication, command(publication, str(path), sources=[asset_ref(source)]))
    output = assets.get(project_id, receipt.changed[0].id)
    assert output.kind == kind
    assert output.provenance.sources == (asset_ref(source),)
    with assets.open_media(project_id, output.id)[0] as stream:
        assert stream.read() == path.read_bytes()


@pytest.mark.cpu
def test_file_boundary_links_empty_and_directory_are_rejected(publication, tmp_path):
    assets, project_id, _, work, _ = publication
    outside = tmp_path / 'outside.md'
    outside.write_text('outside')
    for path in [str(outside), '../outside.md']:
        with pytest.raises(ProjectError, match='本轮执行目录'):
            publish(publication, command(publication, path))
    (work / 'empty.md').touch()
    (work / 'folder').mkdir()
    for path in ['empty.md', 'folder']:
        with pytest.raises(ProjectError, match='非空普通文件'):
            publish(publication, command(publication, path))
    assert not assets.projects.snapshot(project_id).assets


@pytest.mark.cpu
def test_publication_rejects_linked_inputs(publication, tmp_path):
    assets, project_id, _, work, _ = publication
    outside = tmp_path / 'outside.md'; outside.write_text('outside')
    if os.name == 'nt':
        import _winapi
        alias = work / 'link-directory'
        _winapi.CreateJunction(str(tmp_path), str(alias))
        paths = ['link-directory/outside.md']
    else:
        (work / 'link.md').symlink_to(outside)
        (work / 'link-directory').symlink_to(tmp_path, target_is_directory=True)
        paths = ['link.md', 'link-directory/outside.md']
    try:
        for path in paths:
            with pytest.raises(OSError):
                publish(publication, command(publication, path))
    finally:
        if os.name == 'nt': alias.rmdir()
    assert not assets.projects.snapshot(project_id).assets


@pytest.mark.cpu
def test_lost_commit_response_is_recoverable(publication, monkeypatch):
    assets, project_id, _, work, _ = publication
    (work / 'plan.md').write_text('plan')
    value = command(publication, 'plan.md')
    register = assets.register
    def lost(*args, **kwargs):
        register(*args, **kwargs)
        raise OSError('lost response')
    monkeypatch.setattr(assets, 'register', lost)
    with pytest.raises(OSError, match='lost response'):
        publish(publication, value)
    monkeypatch.setattr(assets, 'register', register)
    assert publish(publication, value).status == 'applied'
    assert len(assets.projects.snapshot(project_id).assets) == 1


@pytest.mark.cpu
def test_five_video_outputs_can_be_separate_canvas_items(publication):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('requires ffmpeg and ffprobe')
    assets, project_id, session, work, _ = publication
    source = work / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=32x32:r=24',
        '-frames:v', '12', '-pix_fmt', 'yuv420p', str(source)], check=True)
    source_receipt = publish(publication, command(publication, source.name))
    source_asset = assets.get(project_id, source_receipt.changed[0].id)

    def show(asset, x):
        item_id = uuid4()
        show_command = parse_command({'type': 'canvas.show', 'projectId': project_id, 'commandId': uuid4(),
            'payload': {'item': {'id': item_id, 'projectId': project_id, 'kind': 'video', 'title': asset.name,
                'position': {'x': x, 'y': 0}, 'binding': {'role': 'material', 'objectRef': asset_ref(asset)}}}})
        assert assets.projects.execute(show_command, session=session).status == 'applied'
        return item_id

    source_item = show(source_asset, 0)
    for index in range(5):
        name = f'segment-{index}.mp4'
        shutil.copyfile(source, work / name)
        published = publish(publication, command(publication, name,
            sourceItemId=source_item, sourceAssetId=source_asset.id))
        asset = assets.get(project_id, published.changed[0].id)
        assert asset.metadata.frameRate == 24
        assert asset.provenance.sources == (asset_ref(source_asset),)
        assert asset.provenance.sourceItemId == source_item
        show(asset, (index + 1) * 360)
    snapshot = assets.projects.snapshot(project_id)
    assert len(snapshot.assets) == len(snapshot.canvasItems) == 6
    assert len({asset.id for asset in snapshot.assets}) == 6


@pytest.mark.cpu
def test_artifact_rejects_source_replaced_during_publication(publication, monkeypatch):
    assets, project_id, session, work, _ = publication
    source_assets = []
    for name in ('original.png', 'replacement.png'):
        Image.new('RGB', (13, 7), name == 'original.png').save(work / name)
        receipt = publish(publication, command(publication, name))
        source_assets.append(assets.get(project_id, receipt.changed[0].id))
    original, replacement = source_assets
    item_id = uuid4()
    show = parse_command({'type': 'canvas.show', 'projectId': project_id, 'commandId': uuid4(),
        'payload': {'item': {'id': item_id, 'projectId': project_id, 'kind': 'image', 'title': original.name,
            'position': {'x': 0, 'y': 0}, 'binding': {'role': 'material', 'objectRef': asset_ref(original)}}}})
    assert assets.projects.execute(show, session=session).status == 'applied'

    materialize = parse_command({'type': 'canvas.materialize', 'projectId': project_id, 'commandId': uuid4(),
        'expectedVersions': [{'objectType': 'canvas_item', 'id': item_id, 'revision': 1}],
        'payload': {'itemId': item_id, 'asset': asset_ref(replacement)}})
    register = assets.register

    def replace_then_register(*args, **kwargs):
        assert assets.projects.execute(materialize, session=session).status == 'applied'
        return register(*args, **kwargs)

    monkeypatch.setattr(assets, 'register', replace_then_register)
    (work / 'derived.md').write_text('Derived from the original image')
    artifact = command(publication, 'derived.md', sourceItemId=item_id, sourceAssetId=original.id)
    rejected = publish(publication, artifact)
    assert rejected.status == 'rejected'
    assert rejected.issues[0].code == 'reference_invalid'
    assert rejected.issues[0].objectId == item_id
    assert publish(publication, artifact) == rejected
    assert len(assets.projects.snapshot(project_id).assets) == 2


@pytest.mark.cpu
def test_untrusted_http_cannot_choose_execution_context(publication):
    assets, project_id, session, _, _ = publication
    with TestClient(create_app(assets.projects.local), headers={
        'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}) as client:
        value = command(publication, '/etc/passwd', name='outside.txt')
        response = client.post(f'/api/creation/projects/{project_id}/commands', json=value.model_dump(mode='json'))
        assert response.status_code == 403
        assert not assets.projects.snapshot(project_id).assets


# Result artifacts

# Acceptance: one job delivers its adopted output plus every file it produced.


def wav(seconds=0.2, rate=8000):
    output = BytesIO()
    with wave.open(output, 'wb') as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(b'\x00\x00' * int(rate * seconds))
    return output.getvalue()


class Fanout(Provider):

    def __init__(self, extras=()):
        super().__init__()
        self.extras = extras

    async def generate_all(self, config, task, submitted, *, result_ready=None, recovery_cache=None):
        self.calls.append(task)
        output = BytesIO()
        Image.new('RGB', (32, 24), 'red').save(output, 'PNG')
        return (GeneratedArtifact('png', output.getvalue()), *self.extras)


def runtime(project, provider):
    store, _, _ = project
    configs = ModelConfigs(store.local.repository)
    config = configs.save('image', 'http://127.0.0.1:12345/v1', 'test-image', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none')
    return CreationGeneration(store, configs, provider), config


def configure(project, config):
    store, pid, session = project
    target, spec = media(project, 'image')
    changed = spec.model_copy(update={'prompt': 'Use the source', 'modelConfigId': UUID(config['id'])})
    assert send(store, pid, 'generationSpec.update', session=session,
                versions=[ver('generation_spec', spec)], spec=changed).status == 'applied'
    return target, store.snapshot(pid).generationSpecs[-1]


async def start(project, provider):
    store, pid, session = project
    runner, config = runtime(project, provider)
    target, spec = configure(project, config)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('generation_spec', spec), ver('canvas_item', target)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id,
                     adoptionPolicy='if_current')))
    assert (await runner.execute(command, session=session)).status == 'accepted'
    return runner, store.snapshot(pid).jobs[-1].id


async def run(project, provider):
    store, pid, _ = project
    runner, _ = await start(project, provider)
    await settle(runner)
    return store.snapshot(pid)


async def settle(runner, timeout=30):
    await asyncio.wait_for(asyncio.gather(*(job.future for job in list(runner.jobs.values()))), timeout)


@pytest.mark.cpu
@pytest.mark.anyio
async def test_output_and_its_siblings_commit_together(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_output_and_its_siblings_commit_together(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_extra_files_are_never_adopted_in_place_of_the_output(project)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_each_same_role_sibling_keeps_its_own_handle(project)


async def check_output_and_its_siblings_commit_together(project):
    extra = GeneratedArtifact('wav', wav(), role='audio_track', track='speaker:0')
    store, pid, _ = project
    snapshot = await run(project, Fanout((extra,)))
    job = snapshot.jobs[-1]
    assert job.status == 'succeeded'
    primary = next(result for result in snapshot.results if result.jobId == job.id and result.role == 'primary')
    tracks = [result for result in snapshot.results if result.jobId == job.id and result.role == 'audio_track']
    assert primary.asset == job.asset
    assert [result.track for result in tracks] == ['speaker:0']
    assert tracks[0].asset.assetId != primary.asset.assetId
    assert tracks[0].id == uuid5(job.id, 'result:audio_track::speaker:0')
    extra_handle = uuid5(job.id, 'output-upload:audio_track::speaker:0')
    assert tracks[0].asset.assetId == gateway().upload_asset_id(job.projectId, extra_handle)
    assert snapshot.assets[-1].provenance.jobId == job.id
    canvas = CreationCanvas(store)
    delivery = canvas.job_states(pid, (job.id,))['jobs'][0]['delivery']
    assert [(item['role'], item['track']) for item in delivery['artifacts']] == [('audio_track', 'speaker:0')]
    assert delivery['artifacts'][0]['asset'] == tracks[0].asset.model_dump(mode='json')
    state = await canvas.query(JobStatusQuery(type='job.status', queryId=uuid4(), projectId=pid, objectIds=(job.id,)))
    queried = state['jobs'][0]['delivery']
    assert queried['artifacts'] == delivery['artifacts']


async def check_extra_files_are_never_adopted_in_place_of_the_output(project):
    extra = GeneratedArtifact('wav', wav(), role='audio_track', track='speaker:0')
    snapshot = await run(project, Fanout((extra,)))
    track = next(result for result in snapshot.results if result.role == 'audio_track')
    store, pid, session = project
    current = store.snapshot(pid)
    spec = next(s for s in current.generationSpecs if s.id == track.specId)
    receipt = send(store, pid, 'result.select', session=session, versions=[ver('generation_spec', spec)],
                   specId=spec.id, resultId=track.id)
    assert receipt.status == 'rejected'
    assert any(issue.code == "result_not_adoptable" for issue in receipt.issues)
    assert store.snapshot(pid).generationSpecs[0].currentResultId != track.id
    rejected = send(store, pid, 'result.reject', session=session,
                    versions=[ver('generation_spec', spec), ver('result', track)],
                    specId=spec.id, resultId=track.id, reason={'code': 'poor_quality'})
    assert rejected.status == 'rejected' and rejected.issues[0].code == 'result_not_rejectable'
    assert all(result.feedback is None for result in store.snapshot(pid).results)


async def check_each_same_role_sibling_keeps_its_own_handle(project):
    extras = (GeneratedArtifact('wav', wav(), role='audio_track', track='speaker:0'),
              GeneratedArtifact('wav', wav(0.3), role='audio_track', track='speaker:1'))
    snapshot = await run(project, Fanout(extras))
    job = snapshot.jobs[-1]
    tracks = sorted((result for result in snapshot.results if result.role == 'audio_track'), key=lambda r: r.track)
    assert [result.track for result in tracks] == ['speaker:0', 'speaker:1']
    ids = {result.asset.assetId for result in tracks}
    assert len(ids) == 2


@pytest.mark.cpu
def test_an_unusable_extra_never_reaches_the_project(tmp_path):
    cache = GenerationResults(tmp_path, str(uuid4()))
    with pytest.raises(ProjectError) as rejected:
        cache.save_artifacts([{'role': 'audio_track', 'variant': None, 'track': 'speaker:0', 'suffix': 'xyz', 'data': b''}])
    assert rejected.value.status == 415
    with pytest.raises(ProjectError) as oversized:
        cache.save_artifacts([{'role': 'audio_track', 'variant': None, 'track': 'speaker:0', 'suffix': 'wav',
                               'data': b'\0' * (MAX_ASSET_BYTES + 1)}])
    assert oversized.value.status == 413
    assert cache.artifacts() == ()


@pytest.mark.cpu
def test_artifact_index_survives_a_restart_and_clears_with_the_task(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    check_artifact_index_survives_a_restart_and_clears_with_the_task(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    check_artifact_identity_cannot_leave_the_cache_directory(tmp_path)


def check_artifact_index_survives_a_restart_and_clears_with_the_task(tmp_path):
    task = str(uuid4())
    cache = GenerationResults(tmp_path, task)
    cache.save_artifacts([{'role': 'subtitle', 'variant': 'target_srt', 'track': None, 'suffix': 'srt',
                           'data': '1\n00:00:00,000 --> 00:00:01,000\nHallo\n'.encode()}])
    cache.save_artifact_locators([{'role': 'audio_track', 'variant': None, 'track': 'speaker:0',
                                   'suffix': 'wav', 'url': 'https://example.com/speaker.wav'}])
    reopened = GenerationResults(tmp_path, task)
    record, = reopened.artifacts()
    assert (record['role'], record['variant'], record['suffix']) == ('subtitle', 'target_srt', 'srt')
    assert reopened.artifact_file(record).read_text() == '1\n00:00:00,000 --> 00:00:01,000\nHallo\n'
    assert len(reopened.artifact_locators()) == 1
    reopened.clear()
    assert reopened.artifacts() == ()
    assert reopened.artifact_locators() == ()
    assert not reopened.artifact_file(record).exists()


def check_artifact_identity_cannot_leave_the_cache_directory(tmp_path):
    cache = GenerationResults(tmp_path, str(uuid4()))
    with pytest.raises(ProjectError) as rejected:
        cache.save_artifacts([{'role': '../../escape', 'variant': None, 'track': None, 'suffix': 'wav', 'data': b''}])
    assert rejected.value.status == 409


@pytest.mark.cpu
@pytest.mark.anyio
async def test_a_provider_without_fan_out_still_delivers_one_file():
    class Single(GenerationProviders):
        async def generate(self, config, task, submitted, **kwargs):
            return 'md', b'Actual generated text'

    produced = await Single(None).generate_all(None, {}, None)
    assert [(item.role, item.suffix, item.data) for item in produced] == [('primary', 'md', b'Actual generated text')]


@pytest.mark.cpu
def test_stored_projects_without_a_role_still_load():
    value = ProjectSnapshot.model_validate({'format': 'opendirector-project', 'formatVersion': 2,
        'project': {'id': str(uuid4()), 'name': 'Old'}, 'results': [], 'jobs': [], 'assets': []})
    assert value.results == ()


@pytest.mark.cpu
@pytest.mark.anyio
async def test_an_interrupted_save_replays_every_file_once(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        await check_an_interrupted_save_replays_every_file_once(project, monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        await check_an_interrupted_artifact_save_never_caches_the_primary_alone(project, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    project = make_project_case(tmp_path)
    await check_a_finished_job_never_hides_an_unregistered_sibling(project)


async def check_an_interrupted_save_replays_every_file_once(project, monkeypatch):
    extra = GeneratedArtifact('wav', wav(), role='audio_track', track='speaker:0')
    store, pid, _ = project
    original = CreationGeneration._register_output

    def broken(self, *args, **kwargs):
        raise ProjectError('磁盘写入被中断。', 503)

    monkeypatch.setattr(CreationGeneration, '_register_output', broken)
    runner, job_id = await start(project, Fanout((extra,)))
    await settle(runner)
    failed = store.snapshot(pid).jobs[-1]
    assert (failed.status, failed.recovery, failed.asset) == ('interrupted', 'local', None)
    cache = gateway().results(str(runner.directory(pid)), str(job_id))
    assert [record['track'] for record in cache.artifacts()] == ['speaker:0']

    monkeypatch.setattr(CreationGeneration, '_register_output', original)
    await runner.recover(pid, job_id)
    await settle(runner)
    snapshot = store.snapshot(pid)
    job = next(item for item in snapshot.jobs if item.id == job_id)
    assert job.status == 'succeeded'
    delivered = [result for result in snapshot.results if result.jobId == job_id]
    assert sorted(result.role for result in delivered) == ['audio_track', 'primary']
    assert len({result.asset.assetId for result in delivered}) == 2


async def check_an_interrupted_artifact_save_never_caches_the_primary_alone(project, monkeypatch):
    extra = GeneratedArtifact('wav', wav(), role='audio_track', track='speaker:0')
    store, pid, _ = project

    def broken(self, records):
        raise ProjectError('磁盘写入被中断。', 503)

    monkeypatch.setattr(GenerationResults, 'save_artifacts', broken)
    runner, job_id = await start(project, Fanout((extra,)))
    await settle(runner)
    failed = store.snapshot(pid).jobs[-1]
    assert (failed.status, failed.recovery, failed.asset) == ('interrupted', 'review', None)
    cache = gateway().results(str(runner.directory(pid)), str(job_id))
    assert cache.data() is None
    assert cache.artifacts() == ()


async def check_a_finished_job_never_hides_an_unregistered_sibling(project):
    store, pid, _ = project
    runner, job_id = await start(project, Fanout((GeneratedArtifact('wav', wav(), role='audio_track', track='speaker:0'),)))
    await settle(runner)
    job = next(item for item in store.snapshot(pid).jobs if item.id == job_id)
    pinned = str(runner.directory(pid))
    cache = gateway().results(pinned, str(job_id))
    cache.save_artifacts([{'role': 'audio_track', 'variant': None, 'track': 'speaker:1', 'suffix': 'wav', 'data': wav(0.3)}])
    task = runner.task(job)
    assert cache.artifacts()
    with pytest.raises(ProjectError) as failure:
        runner._commit_output(task, pinned, None, None)
    assert failure.value.code == 'operation_rejected'


@pytest.mark.cpu
@pytest.mark.anyio
async def test_a_subtitle_sidecar_lands_as_a_readable_text_asset(project):
    store, pid, _ = project
    subtitle = '1\n00:00:00,000 --> 00:00:01,000\nHallo\n'
    snapshot = await run(project, Fanout((GeneratedArtifact('srt', subtitle.encode(), role='subtitle', variant='target_srt'),)))
    result = next(item for item in snapshot.results if item.role == 'subtitle')
    stream, asset = CreationAssets(store).open_media(pid, result.asset.assetId)
    with stream:
        assert stream.read().decode() == subtitle
    assert (asset.kind, asset.name) == ('text', 'Use the source-subtitle-target_srt.srt')


class Tracks(Provider):

    async def generate_all(self, config, task, submitted, *, result_ready=None, recovery_cache=None):
        self.calls.append(task)
        return (GeneratedArtifact('wav', wav()), *self.extras)


@pytest.mark.cpu
def test_companion_tracks_of_a_video_primary_are_not_counted_as_versions():
    from types import SimpleNamespace

    from opendirector.application.creation.creation_node_versions import companion_artifact
    item = SimpleNamespace(kind='audio')
    track = SimpleNamespace(role='audio_track')
    speaker = SimpleNamespace(role='primary')
    assert companion_artifact(item, track, SimpleNamespace(kind='audio'), 'video')
    assert companion_artifact(item, track, SimpleNamespace(kind='text'), 'audio')
    assert not companion_artifact(item, track, SimpleNamespace(kind='audio'), 'audio')
    assert not companion_artifact(item, speaker, SimpleNamespace(kind='video'), 'video')
    assert not companion_artifact(item, None, SimpleNamespace(kind='audio'), 'audio')


@pytest.mark.cpu
@pytest.mark.anyio
async def test_a_track_is_offered_as_a_version_but_a_subtitle_is_not(project):
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = configs.save('audio', 'http://127.0.0.1:12345/v1', 'test-audio', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none')
    provider = Tracks()
    provider.extras = (GeneratedArtifact('wav', wav(0.3), role='audio_track', track='speaker:0'),
                       GeneratedArtifact('srt', b'1\n00:00:00,000 --> 00:00:01,000\nHallo\n',
                                         role='subtitle', variant='target_srt'))
    runner = CreationGeneration(store, configs, provider)
    target, spec = media(project, 'audio')
    changed = spec.model_copy(update={'prompt': 'Say hello', 'modelConfigId': UUID(config['id'])})
    assert send(store, pid, 'generationSpec.update', session=session,
                versions=[ver('generation_spec', spec)], spec=changed).status == 'applied'
    spec = store.snapshot(pid).generationSpecs[-1]
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('generation_spec', spec), ver('canvas_item', target)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id,
                     adoptionPolicy='if_current')))
    assert (await runner.execute(command, session=session)).status == 'accepted'
    await settle(runner)
    assert [result.role for result in store.snapshot(pid).results] == ['primary', 'audio_track', 'subtitle']
    snapshot_results = store.snapshot(pid).results
    listing = CreationHistory(store).node_versions(pid, target.id)
    assert sorted(row['asset'].name for row in listing['versions']) == [
        'Say hello-audio_track-speaker-0.wav', 'Say hello.wav']
    assert {row['asset'].name: (row['role'], row['track']) for row in listing['versions']} == {
        'Say hello.wav': ('primary', None),
        'Say hello-audio_track-speaker-0.wav': ('audio_track', 'speaker:0')}
    assert CreationHistory(store).version_counts(pid)['counts'][str(target.id)] == len(listing['versions']) == 2
    assert [(row['role'], row['variant'], row['asset'].name) for row in listing['artifacts']] == [
        ('subtitle', 'target_srt', 'Say hello-subtitle-target_srt.srt')]
    assert listing['artifacts'][0]['inputSnapshot'] is None
    track = next(row for row in listing['versions'] if row['role'] == 'audio_track')
    refused = send(store, pid, 'canvas.applyVersion', session=session,
                   versions=listing['expectedVersions'], itemId=target.id,
                   asset=asset_ref(track['asset']),
                   referencePolicy='follow_current')
    assert refused.status == 'rejected' and refused.issues[0].code == 'result_not_adoptable'
    assert store.snapshot(pid).results == snapshot_results


# Replacement prompt

build = runpy.run_path(str(builtin_skills() / 'character-replacement/scripts/build_canvas_batch.py'))['build']


@pytest.fixture
def case():
    assets = []

    def asset(kind):
        identity = str(uuid4())
        assets.append(dict(id=identity, kind=kind, name=identity, fingerprint='sha256:' + 'b' * 64,
                           revision=1, metadata=dict(frameRate=24, durationSeconds=107 / 24)))
        return identity

    snapshot = dict(project=dict(id=str(uuid4())), canvasItems=[], assets=assets)
    inputs = dict(seed=0, locale='en-US', modelConfigId=str(uuid4()), master=asset('video'),
                  sources=dict(A=asset('video')), portraits=[asset('image'), asset('image')], soundtrack=asset('audio'))
    plan = dict(totalFrames=107, delivery=dict(width=1344, height=768, fps=24), sourceOnly=[],
                segments=[dict(id='A', source=[0, 107], rawFrames=107, portraits=[2, 1], shot='room')],
                timeline=[dict(owner='generated', source=[0, 107], keep=[0, 107], segment='A')])
    prompt = dict(people=[
        dict(source='left performer', portrait=inputs['portraits'][1], appearance='dark curls'),
        dict(source='right performer', portrait=inputs['portraits'][0], appearance='silver hair and glasses')],
        shots=[dict(visible=[1, 2], framing='low two-shot', background='bookcase', action='both wave', speaker=1),
               dict(visible=[2], framing='right close-up', background='window', action='looks left')])
    return snapshot, plan, dict(A=prompt), inputs


@pytest.mark.cpu
def test_shot_bindings_follow_local_picture_order(case):
    operations = build(*case)['batch.json']['payload']['operations']
    spec, = [op['payload']['spec'] for op in operations if op['type'] == 'generationSpec.create']
    prompt = spec['prompt']
    assert '<Subject 3>' in prompt and '<Subject 4>' in prompt
    assert prompt.count('Only <Subject 1> speaks') == 2
    assert 'keeps their mouth still' in prompt
    last = prompt.split('[Shot 2]')[1].split('overall_soundscape:')[0]
    assert '<Subject 4> as <Subject 2>' in last and 'silver hair and glasses' in last
    assert 'Off-screen: <Subject 3>' in last and 'right close-up' in last and 'window' in last
    pictures = [op['payload']['reference']['source']['assetId'] for op in operations if op['type'] == 'reference.add']
    assert pictures[1:] == case[3]['portraits'][::-1]


@pytest.mark.cpu
def test_reject_missing_slot_in_saved_text(case):
    case[2]['A'] = 'Use <Picture 3>.'
    with pytest.raises(ValueError, match='Picture'):
        build(*case)


@pytest.mark.cpu
def test_reject_reordered_picture_ids(case):
    case[1]['segments'][0]['portraits'] = [1, 2]
    with pytest.raises(ValueError, match='portrait'):
        build(*case)


@pytest.mark.cpu
def test_reject_offscreen_speaker(case):
    case[2]['A']['shots'][1]['speaker'] = 1
    with pytest.raises(ValueError, match='speaker'):
        build(*case)


@pytest.mark.cpu
def test_explicit_plain_prompt_is_preserved(case):
    case[2]['A'] = '  Keep <Picture 2> in the right close-up.  '
    operations = build(*case)['batch.json']['payload']['operations']
    spec, = [op['payload']['spec'] for op in operations if op['type'] == 'generationSpec.create']
    assert spec['prompt'] == case[2]['A']


# Replacement batch

# Exercise a planned graph through the same commands used by the CLI.


def build_files(project, tmp_path):
    store, pid, session = project
    video, audio, portrait = (tmp_path / name for name in ('source.mp4', 'audio.m4a', 'portrait.png'))
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=320x192:r=24',
                    '-frames:v', '192', '-pix_fmt', 'yuv420p', str(video)], check=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=523',
                    '-t', '8', str(audio)], check=True)
    Image.new('RGB', (256, 256), 'red').save(portrait)
    importer = CreationToolAssets(store)
    source, sound, picture = [importer.import_file(pid, uuid4(), path.name, path.read_bytes(), session)
                              for path in (video, audio, portrait)]
    sources = {}
    for key, start in [('A', 0), ('B', 85)]:
        path = tmp_path / f'{key}.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(video), '-vf',
                        f'trim=start_frame={start}:end_frame={start+107},setpts=PTS-STARTPTS', str(path)], check=True)
        sources[key] = importer.import_file(pid, uuid4(), path.name, path.read_bytes(), session)['id']
    config = ModelConfigs(store.local.repository).save('video', 'http://127.0.0.1:8000/v1',
        'MiniMaxAI/MiniMax-H3', '', connection_type='self_hosted', protocol='vllm_omni', auth_mode='none',
        capability_auto_check=False)
    plan = dict(totalFrames=192, sourceOnly=[], delivery=dict(fps=24, width=320, height=192),
        segments=[dict(id='A', source=[0, 107], rawFrames=107, portraits=[1], shot='room',
                       guide=dict(segment='B', frames=[0, 21])),
                  dict(id='B', source=[85, 192], rawFrames=107, portraits=[1], shot='room')],
        timeline=[dict(source=[0, 96], owner='generated', segment='A', keep=[0, 96]),
                  dict(source=[96, 192], owner='generated', segment='B', keep=[11, 107])])
    inputs = dict(modelConfigId=config['id'], seed=0, sources=sources,
                  portraits=[picture['id']], soundtrack=sound['id'], master=source['id'], locale='en-US')
    build = runpy.run_path(str(builtin_skills() / 'character-replacement/scripts/build_canvas_batch.py'))['build']
    snapshot = store.snapshot(pid).model_dump(mode='json')
    prompts = dict(A='First turn', B='Second turn')
    paths = []
    for name, value in [('snapshot', snapshot), ('plan', plan), ('prompts', prompts), ('inputs', inputs)]:
        path = tmp_path / f'{name}.json'
        path.write_text(json.dumps(value), encoding='utf-8')
        paths.append(path)
    directory = tmp_path / 'commands'
    subprocess.run([sys.executable, builtin_skills() / 'character-replacement/scripts/build_canvas_batch.py',
                    *paths, '--directory', directory], check=True)
    files = {path.name: json.loads(path.read_text(encoding='utf-8')) for path in directory.iterdir()}
    assert store.snapshot(pid).model_dump(mode='json') == snapshot
    return files, build, snapshot, plan, prompts, inputs, source


@pytest.mark.cpu
@pytest.mark.requires_ffmpeg
def test_build_and_publish_guided_replacement(project, tmp_path):
    store, pid, session = project
    files, build, snapshot, plan, prompts, inputs, source = build_files(project, tmp_path)
    for name in ('batch.json', 'publish.json'):
        command = parse_command(json.loads(json.dumps(files[name])))
        receipt = store.execute(command, session=session)
        assert receipt.status == 'applied', receipt
        assert store.execute(command, session=session) == receipt
    saved = store.snapshot(pid)
    group = next(item for item in saved.canvasItems if item.kind == 'group')
    assert group.runPlan.execution_order() == tuple(UUID(files['identities.json']['items'][key]) for key in ('B', 'A'))
    assert len(saved.references) == 5 and not saved.jobs
    spec = saved.generationSpecs[0]
    for update in ({'prompt': 'Use <Picture 2>.'},
                   {'promptContent': [{'type': 'text', 'text': 'Use <Picture 2>.'}]}):
        revised = {**spec.model_dump(mode='json'), **update}
        refused = send(store, pid, 'generationSpec.update', session=session,
                         versions=[ver('generation_spec', spec)], spec=revised)
        assert refused.status == 'rejected' and refused.issues[0].code == 'reference_invalid'
        message = refused.issues[0].message
        assert 'picture numbers' in localized_error_for_language('en-US', chinese=message, code='reference_invalid', status=409)
        assert '肖像编号' in localized_error_for_language('zh-CN', chinese=message, code='reference_invalid', status=409)
    assert store.snapshot(pid).generationSpecs == saved.generationSpecs
    assert all(item.position.y >= 504 and item.position.y + item.height <= group.height
               for item in saved.canvasItems if item.parentId == group.id and item.id != group.runPlanItemId)
    start = parse_command(files['pipeline-start.json']).payload
    assert start.scope.groupId == group.id and start.cachePolicy == 'reuse'
    assert files['pipeline-plan.json'] == files['pipeline-start.json']['payload']
    _, pipelines, _ = _make_runtime(project, StubProvider())
    preview = asyncio.run(pipelines.plan(pid, start.scope))
    assert not preview['issues'], preview['issues']
    assert not store.snapshot(pid).jobs
    bad = dict(inputs, sources=dict(inputs["sources"], A=source['id']))
    with pytest.raises(ValueError, match='107 frames'):
        build(snapshot, plan, prompts, bad)
    plan['timeline'][1]['keep'] = [10, 106]
    with pytest.raises(ValueError, match='offsets'):
        build(snapshot, plan, prompts, inputs)


@pytest.mark.cpu
@pytest.mark.requires_ffmpeg
def test_publication_and_retries_keep_the_planned_guide(project, tmp_path):
    store, pid, session = project
    files = build_files(project, tmp_path)[0]
    assert store.execute(parse_command(files['batch.json']), session=session).status == 'applied'
    publication = parse_command(files['publish.json'])
    wrong = json.loads(json.dumps(files['publish.json']))
    wrong['commandId'] = str(uuid4())
    wrong['payload']['plan']['entries'][0]['step']['sourceFrames'] = [21, 0]
    rejected = store.execute(parse_command(wrong), session=session)
    assert rejected.status == 'rejected' and rejected.issues[0].code == 'reference_invalid'
    assert store.execute(publication, session=session).status == 'applied'
    saved = store.snapshot(pid)
    spec = next(s for s in saved.generationSpecs if s.parameters.h3Segment)
    guide = next(r for r in saved.references if r.id == spec.parameters.h3Segment.guideReferenceId)
    for frames in ([21, 0], None):
        change = spec.model_dump(mode='json')
        if frames:
            change['parameters']['h3Segment']['sourceFrames'] = frames
        else:
            del change['parameters']['h3Segment']
        assert send(store, pid, 'generationSpec.update', session=session,
                    versions=[ver('generation_spec', spec)], spec=change).status == 'rejected'
    assert send(store, pid, 'reference.remove', session=session, versions=[ver('reference', guide)],
                referenceId=guide.id).status == 'rejected'
    assert store.snapshot(pid).generationSpecs == saved.generationSpecs
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
                spec=spec.model_copy(update={'prompt': 'A revised line'})).status == 'applied'
    from opendirector.domain.creation.generation import ResolvedReference
    from opendirector.domain.creation.pipeline import compile_pipeline
    from opendirector.domain.creation.plan_guides import GUIDE_MISMATCH, submission_matches
    from opendirector_api.localization import localized_error_for_language

    scope = parse_command(files['pipeline-start.json']).payload.scope
    assert not compile_pipeline(store.snapshot(pid), scope).issues
    reversed_segment = spec.parameters.h3Segment.model_copy(update={'sourceFrames': (21, 0)})
    stale = spec.model_copy(update={'parameters': spec.parameters.model_copy(update={'h3Segment': reversed_segment})})
    snapshot = saved.model_copy(update={'generationSpecs': tuple(
        stale if s.id == spec.id else s for s in saved.generationSpecs)})
    issue, = compile_pipeline(snapshot, scope).issues
    assert issue.message == GUIDE_MISMATCH and issue.code == 'reference_invalid'
    assert 'frame order' in localized_error_for_language('en-US', chinese=issue.message, code=issue.code, status=409)
    assert localized_error_for_language('zh-CN', chinese=issue.message, code=issue.code, status=409) == GUIDE_MISMATCH
    source = next(a for a in saved.assets if a.kind == 'video')
    from opendirector.application.creation.creation_canvas import asset_ref
    donor = next(item for item in saved.canvasItems if item.id == guide.source.id)
    resolved = ResolvedReference(referenceId=guide.id, role='reference', asset=asset_ref(source),
                                 metadata=source.metadata, sourceVersion=ver('canvas_item', donor))
    assert submission_matches(saved, spec, (resolved,), issue.itemId)
    assert not submission_matches(saved, stale, (resolved,), None)
    assert not submission_matches(saved, spec, (resolved.model_copy(update={'sourceVersion': None}),), issue.itemId)


@pytest.mark.cpu
@pytest.mark.requires_ffmpeg
def test_prepare_one_published_prompt_edit(project, tmp_path):
    store, pid, session = project
    files, _, _, _, prompts, inputs, _ = build_files(project, tmp_path)
    for name in ('batch.json', 'publish.json'):
        assert store.execute(parse_command(files[name]), session=session).status == 'applied'
    before = store.snapshot(pid)
    snapshot = before.model_dump(mode='json')
    identities = files['identities.json']
    spec = next(s for s in before.generationSpecs if str(s.id) == identities['specs']['A'])
    prompts['A'] = dict(people=[dict(source='left actor', portrait=inputs['portraits'][0], appearance='dark hair')],
                        shots=[dict(visible=[1], framing='wide', background='room', action='waves', speaker=1)])
    script = builtin_skills() / 'character-replacement/scripts/prepare_prompt_edit.py'
    paths = [tmp_path / name for name in ('latest.json', 'commands/identities.json', 'revised.json')]
    paths[0].write_text(json.dumps({**snapshot, 'turnReferences': []}), encoding='utf-8')
    paths[2].write_text(json.dumps(prompts), encoding='utf-8')
    output = subprocess.check_output([sys.executable, script, *paths, '--segment', 'A'])
    assert store.snapshot(pid) == before
    assert {'currentResultId', 'promptContent', 'parameters', 'modelConfigId', 'prompt', 'purpose'} <= set(
        json.loads(output)['payload']['spec'])
    edit = parse_command(json.loads(output))
    assert 'waves' in edit.payload.spec.prompt
    assert edit.payload.spec.model_copy(update={'prompt': spec.prompt}) == spec
    receipt = store.execute(edit, session=session)
    assert receipt.status == 'applied' and store.execute(edit, session=session) == receipt
    after = store.snapshot(pid)
    assert before.references == after.references and not after.jobs
    assert [s for s in after.generationSpecs if s.id != spec.id] == [s for s in before.generationSpecs if s.id != spec.id]
    prepare = runpy.run_path(str(script))['prepare']
    stale = prepare(snapshot, identities, 'A', 'another change')
    assert store.execute(stale, session=session).status != 'applied'
    assert store.snapshot(pid).generationSpecs == after.generationSpecs
    with pytest.raises(ValueError, match='group'):
        prepare(snapshot, dict(identities, specs={'A': identities['specs']['B']}), 'A', 'wrong target')
    with pytest.raises(ValueError, match='portrait'):
        prepare(snapshot, identities, 'A', {**prompts['A'], 'people': [
            dict(prompts['A']['people'][0], portrait=str(uuid4()))]})
    with pytest.raises(ValueError, match='unchanged'):
        prepare(snapshot, identities, 'A', spec.prompt)

    next(s for s in snapshot['generationSpecs'] if s['id'] == str(spec.id))['promptContent'] = [
        {'type': 'text', 'text': spec.prompt}]
    with pytest.raises(ValueError, match='rich prompt'):
        prepare(snapshot, identities, 'A', 'unsafe flatten')

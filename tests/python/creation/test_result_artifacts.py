"""Acceptance: one job delivers its adopted output plus every file it produced."""
import asyncio
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4, uuid5
import wave

from PIL import Image
import pytest

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.creation.creation_canvas import CreationCanvas, asset_ref
from opendirector.application.creation.creation_history import CreationHistory
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.domain.library.assets import MAX_ASSET_BYTES
from opendirector.domain.creation.commands import JobStatusQuery, parse_command
from opendirector.domain.creation.project import ProjectSnapshot
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.generation_results import GenerationResults
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.providers import GeneratedArtifact, GenerationProviders
from opendirector.ports.gateway import gateway
from test_creation_canvas_service import project, media, send, ver
from test_creation_generation_service import anyio_backend, Provider


pytestmark = pytest.mark.cpu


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


@pytest.mark.anyio
async def test_output_and_its_siblings_commit_together(project):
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


@pytest.mark.anyio
async def test_extra_files_are_never_adopted_in_place_of_the_output(project):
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


@pytest.mark.anyio
async def test_each_same_role_sibling_keeps_its_own_handle(project):
    extras = (GeneratedArtifact('wav', wav(), role='audio_track', track='speaker:0'),
              GeneratedArtifact('wav', wav(0.3), role='audio_track', track='speaker:1'))
    snapshot = await run(project, Fanout(extras))
    job = snapshot.jobs[-1]
    tracks = sorted((result for result in snapshot.results if result.role == 'audio_track'), key=lambda r: r.track)
    assert [result.track for result in tracks] == ['speaker:0', 'speaker:1']
    ids = {result.asset.assetId for result in tracks}
    assert len(ids) == 2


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


def test_artifact_index_survives_a_restart_and_clears_with_the_task(tmp_path):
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


def test_artifact_identity_cannot_leave_the_cache_directory(tmp_path):
    cache = GenerationResults(tmp_path, str(uuid4()))
    with pytest.raises(ProjectError) as rejected:
        cache.save_artifacts([{'role': '../../escape', 'variant': None, 'track': None, 'suffix': 'wav', 'data': b''}])
    assert rejected.value.status == 409


@pytest.mark.anyio
async def test_a_provider_without_fan_out_still_delivers_one_file():
    class Single(GenerationProviders):
        async def generate(self, config, task, submitted, **kwargs):
            return 'md', b'Actual generated text'

    produced = await Single(None).generate_all(None, {}, None)
    assert [(item.role, item.suffix, item.data) for item in produced] == [('primary', 'md', b'Actual generated text')]


def test_stored_projects_without_a_role_still_load():
    value = ProjectSnapshot.model_validate({'format': 'opendirector-project', 'formatVersion': 2,
        'project': {'id': str(uuid4()), 'name': 'Old'}, 'results': [], 'jobs': [], 'assets': []})
    assert value.results == ()


@pytest.mark.anyio
async def test_an_interrupted_save_replays_every_file_once(project, monkeypatch):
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


@pytest.mark.anyio
async def test_an_interrupted_artifact_save_never_caches_the_primary_alone(project, monkeypatch):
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


@pytest.mark.anyio
async def test_a_finished_job_never_hides_an_unregistered_sibling(project):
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

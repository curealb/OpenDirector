"""Dubbing submitted the way the assistant submits it: one command, real artifacts.

The canvas and the assistant share the same service, so this test drives the
agent tool gateway instead of calling the command directly and checks the
resulting project, request body and files.
"""
import json
import shutil
import subprocess
from uuid import UUID, uuid4

import httpx
import pytest

from opendirector.agent.tools import AgentTools
from opendirector.application.creation.creation_canvas import asset_ref
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.integrations import volcengine as module
from opendirector.infrastructure.creation_projects import object_index
from opendirector.infrastructure.model_configs import ModelConfigs
from test_creation_canvas_service import project, send, ver  # noqa: F401
from test_creation_generation_service import anyio_backend  # noqa: F401
from test_creation_parameters import done, setup
from test_seed_audio import CONTENT_BASE, MODEL


pytestmark = pytest.mark.cpu


def ffmpeg(*arguments):
    return subprocess.run(['ffmpeg', '-v', 'error', *arguments, '-threads', '1', 'pipe:1'],
                          capture_output=True, check=True).stdout


def clip(seconds=5):
    return ffmpeg('-f', 'lavfi', '-i', f'color=c=teal:s=160x120:d={seconds}:r=12',
                  '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-movflags', 'frag_keyframe+empty_moov',
                  '-f', 'mp4')


def wav(seconds=0.3, frequency=440):
    return ffmpeg('-f', 'lavfi', '-i', f'sine=frequency={frequency}:sample_rate=44100',
                  '-t', str(seconds), '-f', 'mp3')


def storage_account(runner, spec, monkeypatch):
    runner.configs.save_storage(str(spec.modelConfigId), {'accessKey': 'ak', 'secretKey': 'sk',
                                                          'bucket': 'bucket-a', 'region': 'cn-beijing'})
    monkeypatch.setattr(module.tos_transfer, 'put', lambda *arguments, **keywords: None)
    monkeypatch.setattr(module.tos_transfer, 'presign',
                        lambda bucket, region, key, access_key, secret_key, expires=0:
                        f'https://tos.example/{key}')


async def dubbed(project, tmp_path, monkeypatch):
    store, pid, session = project
    assets = CreationToolAssets(store)
    record = assets.import_file(str(pid), str(UUID(int=70)), 'clase.mp4', clip(), session)
    video = assets.assets.get(pid, record['id'])
    dubbed, track, subtitle = clip(5), wav(), b'1\n00:00:00,000 --> 00:00:01,000\nHello\n'
    posted = []

    def handler(request):
        if request.method == 'GET':
            suffix = request.url.path.rsplit('.', 1)[-1]
            body, kind = {'mp4': (dubbed, 'video/mp4'), 'mp3': (track, 'audio/mpeg'),
                          'srt': (subtitle, 'application/x-subrip')}[suffix]
            return httpx.Response(200, content=body, headers={'content-type': kind})
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={'content': {
            'video_url': 'http://fixture.invalid/api/v3/dubbed.mp4',
            'audios': [{'url': 'http://fixture.invalid/api/v3/mix.mp3', 'type': 'composite'}],
            'subtitles': [{'format': 'srt', 'url': 'http://fixture.invalid/api/v3/line.srt'}]}})

    runner, item, spec_id = setup(project, 'audio', dict(
        mode='unified', creationType='audio', taskType='dubbing', targetLanguage='en',
        outputFormat='mp3'), handler, protocol='volcengine', model=MODEL, url=CONTENT_BASE)
    snapshot = store.snapshot(pid)
    spec = next(s for s in snapshot.generationSpecs if s.id == spec_id)
    current = next(i for i in snapshot.canvasItems if i.id == item.id)
    storage_account(runner, spec, monkeypatch)
    source = uuid4()
    assert send(store, pid, 'canvas.show', session=session, item=dict(
        id=source, projectId=pid, kind='video',
        binding=dict(role='material', objectRef=asset_ref(video)))).status == 'applied'
    assert send(store, pid, 'reference.add', session=session,
                versions=[ver('generation_spec', spec), ver('canvas_item', current)],
                reference=dict(id=uuid4(), projectId=pid, targetSpecId=spec_id, order=1,
                               binding='follow_current', source=dict(id=source),
                               role='reference')).status == 'applied'

    business = AgentTools(store, runner, ModelConfigs(tmp_path))
    snapshot = store.snapshot(pid)
    spec = next(s for s in snapshot.generationSpecs if s.id == spec_id)
    current = next(i for i in snapshot.canvasItems if i.id == item.id)
    turn = uuid4()
    receipt = await business.execute(
        pid, turn, session, 'call-1', 'execute_command',
        {'type': 'generation.submit',
         'expectedVersions': [ver('generation_spec', spec), ver('canvas_item', current)],
         'payload': {'specId': str(spec_id), 'expectedSpecRevision': spec.revision,
                     'originItemId': str(item.id)}},
        [], None)
    assert receipt['status'] == 'accepted', receipt
    await done(runner)

    (body,) = posted
    assert body['content'] == [{'type': 'video_url', 'role': 'dubbing_video',
                                'video_url': {'url': body['content'][0]['video_url']['url']}}]
    assert body['dubbing_config'] == {'target_language': 'en'}
    assert 'text' not in body

    after = store.snapshot(pid)
    job = after.jobs[-1]
    assert job.status == 'succeeded', job.errorDetails
    return runner, store, pid, session, turn, body, after


def job_of(snapshot, turn):
    return next(job for job in snapshot.jobs if job.agentRunId == turn)


@pytest.mark.anyio
async def test_the_assistant_dubs_a_video_into_the_target_language(project, tmp_path, monkeypatch):
    runner, store, pid, session, turn, body, after = await dubbed(project, tmp_path, monkeypatch)
    assert body['content'] == [{'type': 'video_url', 'role': 'dubbing_video',
                                'video_url': {'url': body['content'][0]['video_url']['url']}}]
    assert body['dubbing_config'] == {'target_language': 'en'}
    assert 'text' not in body

    job = job_of(after, turn)
    assert job.inputSnapshot.spec.parameters.targetLanguage == 'en'
    assert job.inputSnapshot.spec.parameters.taskType == 'dubbing'
    assert [(entry.role, entry.asset.kind) for entry in job.inputSnapshot.references] == [('reference', 'video')]
    assert job.execution.outputKind == 'video'
    assert sorted(r.role for r in after.results if r.jobId == job.id) == ['audio_track', 'primary', 'subtitle']
    adopted = next(a for a in after.assets if a.id == job.asset.assetId)
    assert adopted.kind == 'video'
    names = sorted(a.name for a in after.assets if a.provenance.jobId == job.id)
    assert names == ['Make an output-audio_track-composite-0.mp3', 'Make an output-subtitle-target_srt.srt',
                     'Make an output.mp4'], names


@pytest.mark.anyio
async def test_the_audio_node_adopts_the_dubbed_video_its_own_job_produced(project, tmp_path, monkeypatch):
    runner, store, pid, session, turn, _, after = await dubbed(project, tmp_path, monkeypatch)
    try:
        job = job_of(after, turn)
        primary = next(a for a in after.assets if a.id == job.asset.assetId)
        item = next(i for i in after.canvasItems if i.kind == 'audio')
        expected = [ver(kind, obj) for (kind, _), obj in object_index(after).items()]
        receipt = send(store, pid, 'canvas.applyVersion', session=session, versions=expected,
                       itemId=item.id, asset=asset_ref(primary), referencePolicy='follow_current')
        assert receipt.status == 'applied', receipt
        applied = next(i for i in store.snapshot(pid).canvasItems if i.id == item.id)
        spec = next(s for s in store.snapshot(pid).generationSpecs
                    if s.id == applied.binding.objectRef.id)
        adopted = next(r for r in after.results if r.asset.assetId == primary.id and r.role == 'primary')
        assert spec.currentResultId == adopted.id
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_the_assistant_places_the_dubbed_voice_on_the_timeline(project, tmp_path, monkeypatch):
    runner, store, pid, session, turn, _, after = await dubbed(project, tmp_path, monkeypatch)
    job = job_of(after, turn)
    voice = next(r for r in after.results if r.jobId == job.id and r.role == 'audio_track')
    picture = next(a for a in after.assets if a.id == job.asset.assetId)
    document = uuid4()

    business = AgentTools(store, runner, ModelConfigs(tmp_path))
    receipt = await business.execute(
        pid, turn, session, 'call-2', 'execute_command',
        {'type': 'editor.create',
         'payload': {'document': {
             'id': str(document), 'projectId': str(pid), 'kind': 'timeline',
             'data': {'width': 160, 'height': 120, 'fps': 24, 'tracks': [
                 {'id': 'visual', 'title': 'Picture', 'kind': 'visual',
                  'clips': [{'id': 'picture', 'inPoint': 0, 'outPoint': 5,
                             'resource': {'asset': asset_ref(picture), 'title': 'Dubbed', 'durationSeconds': 5}}]},
                 {'id': 'voice', 'title': 'Dubbed voice', 'kind': 'audio',
                  'clips': [{'id': 'voice', 'start': 0, 'inPoint': 0, 'outPoint': 0.3,
                             'resource': {'asset': asset_ref(next(a for a in after.assets if a.id == voice.asset.assetId)),
                                          'title': 'Dubbed voice', 'durationSeconds': 0.3}}]}]}}}},
        [], None)

    assert receipt['status'] == 'applied', receipt
    timeline = next(d for d in store.snapshot(pid).editorDocuments if d.id == document)
    assert [track.kind for track in timeline.data.tracks] == ['visual', 'audio']
    assert timeline.data.tracks[1].clips[0].resource.asset.assetId == voice.asset.assetId


async def revoiced(project, tmp_path, monkeypatch):
    store, pid, session = project
    assets = CreationToolAssets(store)
    record = assets.import_file(str(pid), str(UUID(int=71)), 'lesson.mp4', clip(5), session)
    video = assets.assets.get(pid, record['id'])
    speech = wav(1)
    posted = []

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, content=speech,
                                  headers={'content-type': 'audio/mpeg'})
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={'content': {'audios': [
            {'url': 'http://fixture.invalid/api/v3/speech.mp3'}]}})

    runner, item, spec_id = setup(project, 'audio', dict(
        mode='unified', creationType='audio', taskType='text2audio',
        outputFormat='mp3', outputVideo=True),
        handler, protocol='volcengine', model=MODEL, url=CONTENT_BASE)
    snapshot = store.snapshot(pid)
    spec = next(s for s in snapshot.generationSpecs if s.id == spec_id)
    current = next(i for i in snapshot.canvasItems if i.id == item.id)
    storage_account(runner, spec, monkeypatch)
    source = uuid4()
    assert send(store, pid, 'canvas.show', session=session, item=dict(
        id=source, projectId=pid, kind='video',
        binding=dict(role='material', objectRef=asset_ref(video)))).status == 'applied'
    assert send(store, pid, 'reference.add', session=session,
                versions=[ver('generation_spec', spec), ver('canvas_item', current)],
                reference=dict(id=uuid4(), projectId=pid, targetSpecId=spec_id, order=1,
                               binding='follow_current', source=dict(id=source),
                               role='reference')).status == 'applied'

    business = AgentTools(store, runner, ModelConfigs(tmp_path))
    snapshot = store.snapshot(pid)
    spec = next(s for s in snapshot.generationSpecs if s.id == spec_id)
    current = next(i for i in snapshot.canvasItems if i.id == item.id)
    turn = uuid4()
    receipt = await business.execute(
        pid, turn, session, 'call-1', 'execute_command',
        {'type': 'generation.submit',
         'expectedVersions': [ver('generation_spec', spec), ver('canvas_item', current)],
         'payload': {'specId': str(spec_id), 'expectedSpecRevision': spec.revision,
                     'originItemId': str(item.id)}},
        [], None)
    assert receipt['status'] == 'accepted', receipt
    await done(runner)
    (body,) = posted
    assert body['content'][0] == {'type': 'text', 'text': 'Make an output'}
    assert body['content'][-1] == {'type': 'video_url', 'role': 'reference_video',
                                   'video_url': {'url': body['content'][-1]['video_url']['url']}}
    after = store.snapshot(pid)
    job = after.jobs[-1]
    assert job.status == 'succeeded', job.errorDetails
    return runner, store, pid, session, after, job


@pytest.mark.anyio
async def test_the_assistant_returns_a_playable_revoice_for_a_video_reference(project, tmp_path, monkeypatch):
    runner, store, pid, _, after, job = await revoiced(project, tmp_path, monkeypatch)
    try:
        assert job.execution.outputKind == 'video'
        results = [r for r in after.results if r.jobId == job.id]
        assert [(r.role, r.track) for r in results] == [('primary', None), ('audio_track', 'composite:0')]
        primary = next(a for a in after.assets if a.id == job.asset.assetId)
        assert primary.kind == 'video'
        assert primary.name == 'Make an output.mp4'
        track = next(a for a in after.assets if a.provenance.jobId == job.id and a.id != primary.id)
        assert track.kind == 'audio'
        assert track.name == 'Make an output-audio_track-composite-0.mp3'
        media = tmp_path / 'revoiced.mp4'
        media.write_bytes(CreationToolAssets(store).read_bytes(pid, primary.id))
        probe = subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type', '-of', 'csv=p=0', str(media)],
            capture_output=True, check=True, text=True).stdout.split()
        assert sorted(probe) == ['audio', 'video'], probe
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_the_assistant_places_the_revoiced_audio_on_the_timeline(project, tmp_path, monkeypatch):
    runner, store, pid, session, after, job = await revoiced(project, tmp_path, monkeypatch)
    try:
        track = next(a for a in after.assets
                     if a.provenance.jobId == job.id and a.kind == 'audio')
        picture = next(a for a in after.assets if a.id == job.asset.assetId)
        document = uuid4()
        business = AgentTools(store, runner, ModelConfigs(tmp_path))
        receipt = await business.execute(
            pid, job.agentRunId, session, 'call-2', 'execute_command',
            {'type': 'editor.create',
             'payload': {'document': {
                 'id': str(document), 'projectId': str(pid), 'kind': 'timeline',
                 'data': {'width': 160, 'height': 120, 'fps': 24, 'tracks': [
                     {'id': 'visual', 'title': 'Picture', 'kind': 'visual',
                      'clips': [{'id': 'picture', 'inPoint': 0, 'outPoint': 5,
                                 'resource': {'asset': asset_ref(picture), 'title': 'Revoiced',
                                              'durationSeconds': 5}}]},
                     {'id': 'voice', 'title': 'Revoiced voice', 'kind': 'audio',
                      'clips': [{'id': 'voice', 'start': 0, 'inPoint': 0, 'outPoint': 1,
                                 'resource': {'asset': asset_ref(track), 'title': 'Revoiced voice',
                                              'durationSeconds': 1}}]}]}}}},
            [], None)
        assert receipt['status'] == 'applied', receipt
        timeline = next(d for d in store.snapshot(pid).editorDocuments if d.id == document)
        assert [track.kind for track in timeline.data.tracks] == ['visual', 'audio']
        assert timeline.data.tracks[1].clips[0].resource.asset.assetId == track.id
    finally:
        await runner.close()

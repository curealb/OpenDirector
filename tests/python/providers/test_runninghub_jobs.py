"""Exercise RunningHub paid task boundaries through the shared project commands."""
import base64
import hmac
from datetime import datetime, timedelta
from io import BytesIO
import json
import subprocess
from uuid import uuid4

import httpx
from PIL import Image
import pytest

from generation_helpers import command, new_project, settled
from test_creation_canvas_service import send, ver

from opendirector.agent.tools import AgentTools
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.application.creation import creation_generation
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.providers.runninghub_models import BASE, MODEL
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.providers import GenerationProviders


pytestmark = pytest.mark.cpu


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture(scope='module')
def videos(tmp_path_factory):
    folder = tmp_path_factory.mktemp('runninghub')
    clips = {}
    for name, height in [('draft', 480), ('final', 1080)]:
        path = folder / f'{name}.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color=blue:s={height}x{height}:r=8',
                        '-t', '3', '-c:v', 'libx264', '-preset', 'ultrafast', str(path)], check=True)
        clips[name] = path.read_bytes()
    return clips


def finalize(snapshot, source, previous=None):
    spec, item = snapshot.generationSpecs[-1], snapshot.canvasItems[-1]
    return parse_command(dict(commandId=uuid4(), projectId=snapshot.project.id, type='generation.submit',
        expectedVersions=[ver('generation_spec', spec), ver('canvas_item', item)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=item.id,
                     sourceDraftJobId=source, confirmedUnknownJobId=previous, adoptionPolicy='candidate_only')))


@pytest.mark.anyio
async def test_unknown_final_requires_confirmation_of_latest_attempt_after_reopen(tmp_path, videos):
    project = new_project(tmp_path)
    projects, pid, session = project
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', BASE, MODEL, 'test-runninghub-key', protocol='runninghub')
    posts = []

    def handle(request):
        if request.method == 'GET':
            return httpx.Response(200, content=videos['draft'])
        if request.url.path.endswith('/query'):
            return httpx.Response(200, json=dict(taskId='draft', status='SUCCESS',
                results=[dict(outputType='mp4', url='https://93.184.216.34/draft.mp4')]))
        if request.url.path.endswith('/draft-to-video'):
            posts.append(json.loads(request.content))
            raise httpx.ReadTimeout('timeout', request=request)
        return httpx.Response(200, json=dict(taskId='draft', status='QUEUED'))

    def start(store):
        runner = CreationGeneration(store, configs)
        runner.provider = GenerationProviders(runner.store, httpx.MockTransport(handle), poll_interval=0, retry_delays=())
        return runner

    runner = start(projects)
    request = command(project, model, prompt='fish', parameters=dict(resolution='480P', durationSeconds=3, aspectRatio='1:1'))
    await runner.execute(request, session=session)
    await settled(runner)
    saved = projects.snapshot(pid)
    draft = saved.jobs[-1]
    assert (await runner.execute(finalize(saved, draft.id), session=session)).status == 'accepted'
    await settled(runner)
    await runner.close()
    projects = CreationProjects(projects.local)
    runner = start(projects)
    saved = projects.snapshot(pid)
    unknown = saved.jobs[-1]
    assert unknown.errorDetails.category == 'submission_unknown' and unknown.recovery == 'review'
    assert not unknown.resumeAllowed and not unknown.externalTaskId
    for previous in (None, draft.id):
        blocked = await runner.execute(finalize(saved, draft.id, previous), session=session)
        assert blocked.issues[0].code == 'submission_unknown'
    assert len(posts) == 1
    confirmed = finalize(saved, draft.id, unknown.id)
    forged = confirmed.model_dump(mode='json', include={'type', 'payload', 'expectedVersions'})
    rejected = await AgentTools(projects, runner, configs).execute(
        pid, uuid4(), session, 'retry', 'execute_command', forged, [], None)
    assert rejected['issues'][0]['code'] == 'submission_unknown', rejected
    assert (await runner.execute(confirmed, session=session)).issues[0].code == 'submission_unknown'
    assert len(projects.snapshot(pid).jobs) == 2 and len(posts) == 1
    confirmed = finalize(saved, draft.id, unknown.id)
    assert (await runner.execute(confirmed, session=session, consent_job_id=unknown.id)).status == 'accepted'
    await settled(runner)
    saved = projects.snapshot(pid)
    assert saved.jobs[-1].previousJobId == unknown.id
    stale = finalize(saved, draft.id, unknown.id)
    rejected = await runner.execute(stale, session=session, consent_job_id=unknown.id)
    assert rejected.issues[0].code == 'submission_unknown'
    await runner.close()
    assert len(posts) == 2 and posts[0] == posts[1]


@pytest.mark.anyio
async def test_historical_draft_uses_original_remote_id_after_edit_and_reopen(tmp_path, videos, monkeypatch):
    project = new_project(tmp_path)
    projects, pid, session = project
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', BASE, MODEL, 'test-runninghub-key', protocol='runninghub')
    calls = []
    offline = True

    def handle(request):
        if request.method == 'GET':
            assert 'authorization' not in request.headers
            return httpx.Response(200, content=videos[request.url.path[1:-4]])
        body = json.loads(request.content)
        if request.url.path.endswith('/query'):
            task = body['taskId']
            if offline and task == 'final':
                raise httpx.ReadTimeout('temporary', request=request)
            return httpx.Response(200, json={'taskId': task, 'status': 'SUCCESS', 'results': [
                {'outputType': 'mp4', 'url': f'https://93.184.216.34/{task}.mp4'}]})
        calls.append((request.url.path, body))
        return httpx.Response(200, json={'taskId': 'draft' if len(calls) == 1 else 'final', 'status': 'QUEUED'})

    def open_runner(store):
        runner = CreationGeneration(store, configs)
        runner.provider = GenerationProviders(runner.store, httpx.MockTransport(handle), poll_interval=0, retry_delays=())
        return runner

    runner = open_runner(projects)
    request = command(project, model, prompt='original', parameters=dict(resolution='480P', durationSeconds=3, aspectRatio='1:1'))
    assert (await runner.execute(request, session=session)).status == 'accepted'
    await settled(runner)
    await runner.close()
    saved = projects.snapshot(pid)
    draft, spec = saved.jobs[-1], saved.generationSpecs[-1]
    assert draft.status == 'succeeded', draft.errorDetails
    assert draft.runningHubSucceededAt and draft.externalTaskId == 'draft'
    expected = hmac.digest(b'test-runninghub-key', f"runninghub:{model['id']}".encode(), 'sha256').hex()
    assert draft.adapterParameters['connectionId'] == expected
    assert calls[0] == ('/openapi/v2/kling-v4.5-preview/text-to-video', {
        'prompt': 'original', 'resolution': '480p', 'duration': '3', 'aspectRatio': '1:1', 'watermark': False})
    assert send(projects, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
                spec=spec.model_copy(update={'prompt': 'edited'})).status == 'applied'

    projects = CreationProjects(projects.local)
    runner = open_runner(projects)
    current = projects.snapshot(pid)
    configs.save('video', BASE, MODEL, 'different-key', model['id'], protocol='runninghub')
    assert runner.prepare(finalize(current, draft.id), session=session).issues[0].code == 'runninghub_account'
    configs.save('video', BASE, MODEL, 'test-runninghub-key', model['id'], protocol='runninghub')

    class Expired(datetime):
        @classmethod
        def now(cls, tz=None):
            return draft.runningHubSucceededAt + timedelta(days=14)

    with monkeypatch.context() as patch:
        patch.setattr(creation_generation, 'datetime', Expired)
        assert runner.prepare(finalize(current, draft.id), session=session).issues[0].code == 'runninghub_expired'
    assert len(projects.snapshot(pid).jobs) == 1
    item = current.canvasItems[-1]
    assert send(projects, pid, 'canvas.update', session=session, versions=[ver('canvas_item', item)],
                itemId=item.id, locked=True).status == 'applied'
    locked = projects.snapshot(pid)
    detached = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('generation_spec', locked.generationSpecs[-1])],
        payload=dict(specId=spec.id, expectedSpecRevision=locked.generationSpecs[-1].revision, sourceDraftJobId=draft.id)))
    assert runner.prepare(detached, session=session).issues[0].code == 'role_restricted'
    assert send(projects, pid, 'canvas.update', session=session, versions=[ver('canvas_item', locked.canvasItems[-1])],
                itemId=item.id, locked=False).status == 'applied'
    tools, turn = AgentTools(projects, runner, configs), uuid4()
    versions = await tools.execute(pid, turn, session, 'history', 'query',
                                   dict(type='generationSpec.versions', objectId=str(spec.id)), [], None)
    source = versions['results'][0]['job']
    assert source['id'] == str(draft.id) and source['runningHubSucceededAt']
    convert = finalize(projects.snapshot(pid), source['id']).model_dump(mode='json', include={'type', 'payload', 'expectedVersions'})
    receipt = await tools.execute(pid, turn, session, 'finalize', 'execute_command', convert, [], None)
    assert receipt['status'] == 'accepted', receipt
    await settled(runner)
    await runner.close()
    assert projects.snapshot(pid).jobs[-1].recovery == 'remote'
    offline = False
    runner = open_runner(projects)
    replay = await AgentTools(projects, runner, configs).execute(pid, turn, session, 'finalize', 'execute_command', convert, [], None)
    assert replay == receipt
    await settled(runner)
    await runner.close()
    saved = projects.snapshot(pid)
    final = saved.jobs[-1]
    assert final.status == 'succeeded', final.errorDetails
    assert final.inputSnapshot.sourceDraftJobId == draft.id
    assert final.inputSnapshot.spec.prompt == 'original' and saved.generationSpecs[-1].prompt == 'edited'
    assert final.externalTaskId == 'final' and final.agentCallId == 'finalize'
    assert len(calls) == 2 and calls[-1] == ('/openapi/v2/kling-v4.5-preview/draft-to-video',
                                             {'taskId': 'draft', 'watermark': False})
    assert [a.metadata.height for a in saved.assets] == [480, 1080]
    assert len(saved.results) == 2 and saved.generationSpecs[-1].currentResultId == spec.currentResultId
    assert runner.prepare(finalize(saved, draft.id), session=session).issues[0].code == 'draft_final_exists'
    assert runner.prepare(finalize(saved, final.id), session=session).issues[0].code == 'runninghub_draft'
    assert 'test-runninghub-key' not in saved.model_dump_json()
    assert send(projects, pid, 'result.select', session=session, versions=[ver('generation_spec', saved.generationSpecs[-1])],
                specId=spec.id, resultId=saved.results[-1].id).status == 'applied'


@pytest.mark.anyio
async def test_runninghub_download_releases_capacity_and_preserves_first_success_on_restart(tmp_path, videos):
    project = new_project(tmp_path)
    projects, pid, session = project
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', BASE, MODEL, 'test-runninghub-key', protocol='runninghub')
    submissions, downloads = [], []

    def handle(request):
        if request.method == 'GET':
            job = runner.projects.snapshot(pid).jobs[0]
            downloads.append((runner.projects.execution.buckets[BASE].active, job.phase, job.runningHubSucceededAt))
            if len(downloads) == 1:
                raise httpx.ReadTimeout('interrupted', request=request)
            return httpx.Response(200, content=videos['draft'])
        if request.url.path.endswith('/query'):
            assert json.loads(request.content)['taskId'] == 'draft'
            return httpx.Response(200, json={'taskId': 'draft', 'status': 'SUCCESS', 'results': [
                {'outputType': 'mp4', 'url': 'https://93.184.216.34/draft.mp4'}]})
        submissions.append(request.url.path)
        return httpx.Response(200, json={'taskId': 'draft', 'status': 'QUEUED'})

    def open_runner(store):
        service = CreationGeneration(store, configs)
        service.provider = GenerationProviders(service.store, httpx.MockTransport(handle), poll_interval=0, retry_delays=())
        return service

    runner = open_runner(projects)
    request = command(project, model, parameters=dict(resolution='480P', durationSeconds=3, aspectRatio='1:1'))
    assert (await runner.execute(request, session=session)).status == 'accepted'
    await settled(runner)
    await runner.close()
    first = projects.snapshot(pid).jobs[0]
    assert first.recovery == 'remote' and first.runningHubSucceededAt
    assert downloads == [(0, 'poll', first.runningHubSucceededAt)]
    runner = open_runner(CreationProjects(projects.local))
    await runner.start()
    await settled(runner)
    await runner.close()
    saved = runner.projects.snapshot(pid)
    assert saved.jobs[0].status == 'succeeded' and len(saved.results) == 1
    assert saved.jobs[0].runningHubSucceededAt == first.runningHubSucceededAt
    assert downloads == [(0, 'poll', first.runningHubSucceededAt)] * 2
    assert len(submissions) == 1


@pytest.mark.anyio
async def test_agent_tail_only_with_empty_prompt_keeps_frame_role_and_bytes(tmp_path, videos):
    projects, pid, session = new_project(tmp_path)
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', BASE, MODEL, 'test-runninghub-key', protocol='runninghub')
    image = BytesIO()
    Image.new('RGB', (400, 400), 'red').save(image, 'PNG')
    source = CreationToolAssets(projects).import_file(str(pid), str(uuid4()), 'tail.png', image.getvalue(), session)
    spec_id, item_id = uuid4(), uuid4()
    receipt = send(projects, pid, 'canvas.createGeneration', session=session,
        spec=dict(id=spec_id, projectId=pid, kind='video', purpose='generation', modelConfigId=model['id'],
                  parameters=dict(videoMode='first_frame', durationSeconds=3, resolution='480P')),
        item=dict(id=item_id, projectId=pid, kind='video', binding=dict(role='generation', objectRef=dict(id=spec_id))),
        references=[dict(id=uuid4(), projectId=pid, targetSpecId=spec_id, binding='pinned', role='last_frame', order=0,
                         source=dict(assetId=source['id'], revision=1, fingerprint=source['fingerprint'], kind='image'))])
    assert receipt.status == 'applied'
    posted = []

    def handle(request):
        if request.method == 'GET':
            return httpx.Response(200, content=videos['draft'])
        if request.url.path.endswith('/query'):
            return httpx.Response(200, json={'taskId': 'tail', 'status': 'SUCCESS', 'results': [
                {'outputType': 'mp4', 'url': 'https://93.184.216.34/tail.mp4'}]})
        posted.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={'taskId': 'tail', 'status': 'QUEUED'})

    runner = CreationGeneration(projects, configs)
    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(handle), poll_interval=0)
    snapshot = projects.snapshot(pid)
    spec, item = snapshot.generationSpecs[-1], snapshot.canvasItems[-1]
    tools = AgentTools(projects, runner, configs)
    receipt = await tools.execute(pid, uuid4(), session, 'tail', 'execute_command', dict(
        type='generation.submit', expectedVersions=[ver('generation_spec', spec), ver('canvas_item', item)],
        payload=dict(specId=str(spec.id), expectedSpecRevision=spec.revision, originItemId=str(item.id))), [], None)
    assert receipt['status'] == 'accepted', receipt
    await settled(runner)
    await runner.close()
    assert posted == [('/openapi/v2/kling-v4.5-preview/image-to-video', dict(
        lastImageUrl='data:image/png;base64,' + base64.b64encode(image.getvalue()).decode(),
        duration='3', resolution='480p', watermark=False))]
    job = projects.snapshot(pid).jobs[-1]
    assert job.status == 'succeeded' and job.inputSnapshot.references[0].role == 'last_frame'

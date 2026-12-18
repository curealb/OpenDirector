"""Ark video inputs reach the wire through the existing connection-owned TOS uploader."""
import asyncio
import base64
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from opendirector.domain.projects import ProjectError
from opendirector.integrations.volcengine import VolcengineGeneration

pytestmark = pytest.mark.cpu
BASE = 'https://ark.cn-beijing.volces.com/api/plan/v3'
STORAGE = dict(accessKey='storage-ak', secretKey='storage-sk', bucket='fixture-bucket', region='cn-beijing')
DATA = (Path(__file__).resolve().parents[2] / 'fixtures/timeline-text/visual-a.mp4').read_bytes()


class Media:
    def __init__(self, mime):
        self.mime = mime
        self.id = str(uuid4())

    def asset(self, project_id, asset_id):
        assert asset_id == self.id
        return DATA, dict(id=self.id, name='reference.mov' if self.mime == 'video/quicktime' else 'reference.mp4',
            type=self.mime, kind='video', durationMs=1000,
            fingerprint='sha256:' + hashlib.sha256(DATA).hexdigest())


def configuration(*, model='doubao-seedance-2.5', url=BASE, **extra):
    return dict(kind='video', modelId=model, url=url, apiKey='model-key',
                protocol='volcengine', authMode='bearer', **extra)


def task(media):
    return dict(id=str(uuid4()), projectId=str(uuid4()), kind='video', videoMode='reference',
                prompt='Follow the reference motion', referenceIds=[media.id],
                parameters={'duration': 5.0, 'resolution': '720p'})


@pytest.mark.parametrize('mime,suffix', [('video/mp4', '.mp4'), ('video/quicktime', '.mov')])
@pytest.mark.parametrize('model,url', [('doubao-seedance-2.5', BASE),
                                     ('ByteDance-Seedance-2.5', 'https://gateway.test/doubao/api/v3')])
def test_video_bytes_are_uploaded_and_the_signed_url_reaches_ark(mime, suffix, model, url):
    media = Media(mime)
    request = task(media)
    before = json.loads(json.dumps(request))
    uploads, posts, accepted = [], [], []

    def handle(http):
        if http.url.host.endswith('.tos-cn-beijing.volces.com'):
            assert http.method == 'PUT'
            assert http.content == DATA
            assert http.headers['content-type'] == mime
            assert http.url.path.endswith(suffix)
            assert 'storage-ak' in http.headers['authorization']
            assert 'model-key' not in str(http.headers)
            uploads.append(http)
            return httpx.Response(200)
        if http.method == 'POST':
            assert http.headers['authorization'] == 'Bearer model-key'
            assert 'storage-sk' not in str(http.headers)
            posts.append(json.loads(http.content))
            return httpx.Response(200, json={'id': 'remote-original'})
        if http.url.host == 'cdn.test':
            assert 'authorization' not in http.headers
            return httpx.Response(200, content=b'fixture-output')
        return httpx.Response(200, json={'status': 'succeeded', 'content': {'video_url': 'https://cdn.test/result.mp4'}})

    async def submitted(value):
        accepted.append(value)

    provider = VolcengineGeneration(media, httpx.MockTransport(handle), poll_interval=0)
    assert asyncio.run(provider.generate(configuration(model=model, url=url, storage=STORAGE), request, submitted)) == ('mp4', b'fixture-output')
    assert len(uploads) == len(posts) == 1
    assert accepted == ['remote-original']
    content = posts[0]['content']
    assert [part['type'] for part in content] == ['text', 'video_url']
    assert content[1]['role'] == 'reference_video'
    url = httpx.URL(content[1]['video_url']['url'])
    assert url.host == uploads[0].url.host and url.path == uploads[0].url.path
    assert url.params['X-Tos-Expires'] == '3600'
    assert url.params['X-Tos-Signature']
    assert posts[0]['model'] == model
    assert posts[0]['duration'] == 5 and type(posts[0]['duration']) is int
    assert request == before


def test_missing_storage_stops_preparation_and_submission_without_network():
    media = Media('video/mp4')
    request = task(media)
    calls = []
    provider = VolcengineGeneration(media, httpx.MockTransport(lambda http: calls.append(http)))
    with pytest.raises(ProjectError) as prepared:
        provider.prepare_inputs(request['projectId'], request, configuration())
    assert prepared.value.code == 'seed_audio_storage'
    with pytest.raises(ProjectError):
        asyncio.run(provider.generate(configuration(), request, None))
    assert calls == []


def test_failed_storage_upload_does_not_submit_text_only():
    media = Media('video/mp4')
    calls = []
    def handle(http):
        calls.append(http)
        assert http.method == 'PUT'
        return httpx.Response(403)
    provider = VolcengineGeneration(media, httpx.MockTransport(handle))
    with pytest.raises(ProjectError) as failure:
        asyncio.run(provider.generate(configuration(storage=STORAGE), task(media), None))
    assert failure.value.code == 'seed_audio_storage_rejected'
    assert len(calls) == 1


def test_changed_reference_bytes_stop_before_upload_or_model_submission():
    class ChangedMedia(Media):
        def asset(self, *args):
            data, meta = super().asset(*args)
            return data + b'changed', meta
    media = ChangedMedia('video/mp4')
    calls = []
    provider = VolcengineGeneration(media, httpx.MockTransport(lambda request: calls.append(request)))
    with pytest.raises(ProjectError):
        asyncio.run(provider.generate(configuration(storage=STORAGE), task(media), None))
    assert calls == []


def test_recovery_only_polls_original_task_without_reading_or_uploading_inputs():
    class MissingMedia:
        def asset(self, *args):
            raise AssertionError('Recovery must not read old references')
    calls = []
    def handle(http):
        calls.append(http)
        assert http.method == 'GET'
        if http.url.host == 'cdn.test':
            return httpx.Response(200, content=b'original-result')
        assert http.url.path.endswith('/remote-original')
        return httpx.Response(200, json={'status': 'succeeded', 'content': {'video_url': 'https://cdn.test/original.mp4'}})
    provider = VolcengineGeneration(MissingMedia(), httpx.MockTransport(handle))
    request = dict(kind='video', externalTaskId='remote-original', prompt='saved prompt')
    assert asyncio.run(provider.generate(configuration(), request, None)) == ('mp4', b'original-result')
    assert len(calls) == 2


def test_mixed_inputs_keep_roles_video_order_and_shared_uploads(monkeypatch):
    one = 'data:video/mp4;base64,' + base64.b64encode(b'video-one').decode()
    two = 'data:video/quicktime;base64,' + base64.b64encode(b'video-two').decode()
    prepared = dict(prompt='mixed', images=['data:image/png;base64,aW1hZ2U='], imageRoles=['reference_image'],
                    audios=['data:audio/wav;base64,YXVkaW8='], videos=[one, two, one],
                    rules={'requestBytes': 100000})
    monkeypatch.setattr('opendirector.integrations.volcengine.generation_references', lambda *args: prepared)
    uploads, bodies = [], []
    def handle(http):
        if http.method == 'PUT':
            uploads.append(http.content)
            return httpx.Response(200)
        if http.method == 'POST':
            bodies.append(json.loads(http.content))
            return httpx.Response(200, json={'id': 'mixed-original'})
        if http.url.host == 'cdn.test':
            return httpx.Response(200, content=b'mixed-result')
        return httpx.Response(200, json={'status': 'succeeded', 'content': {'video_url': 'https://cdn.test/mixed.mp4'}})
    async def accepted(value):
        assert value == 'mixed-original'
    provider = VolcengineGeneration(None, httpx.MockTransport(handle))
    asyncio.run(provider.generate(configuration(storage=STORAGE), dict(id='mixed', kind='video',
        videoMode='reference', prompt='mixed', parameters={}), accepted))
    assert uploads == [b'video-one', b'video-two']
    content = bodies[0]['content']
    assert [p['type'] for p in content] == ['text', 'image_url', 'audio_url', 'video_url', 'video_url', 'video_url']
    assert [p['role'] for p in content[1:]] == ['reference_image', 'reference_audio'] + ['reference_video'] * 3
    assert content[3]['video_url'] == content[5]['video_url']
    assert content[3]['video_url'] != content[4]['video_url']


def test_video_availability_describes_the_actual_request():
    from types import SimpleNamespace
    from opendirector.application.providers.model_availability import generation_request
    reference = SimpleNamespace(transmission='content', role='reference', asset=SimpleNamespace(kind='video'))
    spec = SimpleNamespace(kind='video', parameters=SimpleNamespace(videoMode='reference'))
    request = generation_request(configuration(), spec, [reference], parameters={'duration': 5.0})
    assert request.profile == 'video_to_video'
    assert request.path == '/api/plan/v3/contents/generations/tasks'
    assert dict(request.input_counts) == {'text': 1, 'video': 1, 'reference_video': 1}


@pytest.mark.parametrize('configured', [False, True])
def test_http_admission_and_completed_job_preserve_video_input(tmp_path, monkeypatch, configured):
    from fastapi.testclient import TestClient
    from opendirector.application.creation import creation_generation
    from opendirector.infrastructure.local_projects import LocalProjects
    from opendirector.integrations.providers import GenerationProviders
    from opendirector_api.main import create_app
    import time

    posts, uploads = [], []
    def handle(http):
        if http.url.host.endswith('.tos-cn-beijing.volces.com'):
            assert http.method == 'PUT' and http.content == DATA
            uploads.append(http)
            return httpx.Response(200)
        if http.method == 'POST':
            posts.append(json.loads(http.content))
            return httpx.Response(200, json={'id': 'http-original'})
        if http.url.host == 'cdn.test':
            return httpx.Response(200, content=DATA)
        return httpx.Response(200, json={'status': 'succeeded', 'content': {'video_url': 'https://cdn.test/fixture.mp4'}})
    monkeypatch.setattr(creation_generation, 'GenerationProviders',
        lambda media: GenerationProviders(media, httpx.MockTransport(handle), poll_interval=0))
    pid, session = str(uuid4()), str(uuid4())
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}
    path = f'/api/creation/projects/{pid}'
    with TestClient(create_app(LocalProjects(tmp_path)), headers=headers) as client:
        def command(kind, payload, versions=()):
            response = client.post(path + '/commands', json=dict(commandId=str(uuid4()), projectId=pid,
                type=kind, payload=payload, expectedVersions=list(versions)))
            assert response.status_code == 200, response.text
            return response.json()
        model = client.post('/api/model-configs', json=dict(kind='video', url=BASE,
            protocol='volcengine', modelId='doubao-seedance-2.5', apiKey='model-key', capabilityAutoCheck=False)).json()
        if configured:
            assert client.post(f"/api/model-services/{model['id']}/storage", json=STORAGE).status_code == 200
        assert command('project.create', {'name': 'Ark video HTTP test'})['status'] == 'applied'
        assert client.post(path + '/open').status_code == 200
        upload = str(uuid4())
        assert client.put(path + '/uploads/' + upload, content=DATA,
            headers={'X-Asset-Name': 'reference.mp4', 'X-Asset-Kind': 'video'}).status_code == 200
        assert command('asset.import', dict(uploadHandle=upload, name='reference.mp4', expectedKind='video'))['status'] == 'applied'
        asset = client.get(path).json()['assets'][-1]
        spec_id, item_id = str(uuid4()), str(uuid4())
        assert command('creation.batch', {'operations': [
            {'type': 'generationSpec.create', 'payload': {'spec': dict(id=spec_id, projectId=pid,
                kind='video', purpose='generation', modelConfigId=model['id'], prompt='Follow the reference motion',
                parameters={'videoMode': 'reference', 'durationSeconds': 5.0, 'resolution': '720P'})}},
            {'type': 'canvas.show', 'payload': {'item': dict(id=item_id, projectId=pid, kind='video',
                binding={'role': 'generation', 'objectRef': {'id': spec_id}})}}
        ]})['status'] == 'applied'
        def versions():
            snapshot = client.get(path).json()
            spec = next(x for x in snapshot['generationSpecs'] if x['id'] == spec_id)
            item = next(x for x in snapshot['canvasItems'] if x['id'] == item_id)
            return [dict(objectType='generation_spec', id=spec_id, revision=spec['revision']),
                    dict(objectType='canvas_item', id=item_id, revision=item['revision'])]
        assert command('reference.add', {'reference': dict(id=str(uuid4()), projectId=pid,
            targetSpecId=spec_id, role='reference', binding='pinned',
            source={k: asset[k] for k in ('revision', 'fingerprint', 'kind')} | {'assetId': asset['id']})}, versions())['status'] == 'applied'
        receipt = command('generation.submit', dict(specId=spec_id, expectedSpecRevision=versions()[0]['revision'],
            originItemId=item_id), versions())
        if not configured:
            assert receipt['status'] == 'rejected'
            assert receipt['issues'][0]['code'] == 'seed_audio_storage'
            assert client.get(path).json()['jobs'] == []
            assert posts == uploads == []
            return
        assert receipt['status'] == 'accepted', receipt
        for _ in range(100):
            snapshot = client.get(path).json()
            job = snapshot['jobs'][-1]
            if job['status'] in {'failed', 'succeeded'}:
                break
            time.sleep(.05)
        assert job['status'] == 'succeeded', job.get('errorDetails')
        assert len(uploads) == len(posts) == 1
        assert job['inputSnapshot']['references'][0]['asset']['assetId'] == asset['id']
        assert job['inputSnapshot']['references'][0]['transmission'] == 'content'
        assert posts[0]['content'][1]['type'] == 'video_url'
        stored = json.dumps(snapshot)
        assert all(secret not in stored for secret in ('storage-ak', 'storage-sk', 'model-key', 'X-Tos-Signature'))

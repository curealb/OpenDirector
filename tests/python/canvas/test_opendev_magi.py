import asyncio
import json
import socket
import subprocess
from io import BytesIO
from uuid import uuid4

import httpx
import pytest
from generation_helpers import command, new_project, settled
from opendirector.agent.tools import AgentTools
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.domain.generation import GenerationError
from opendirector.domain.providers.opendev_magi import BASE, MODEL, PROTOCOL
from opendirector.infrastructure.generation_results import GenerationResults
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.nextlabs_upload import upload_reference
from opendirector.integrations.providers import GenerationProviders
from opendirector.media.image_normalize import normalize_reference_image
from PIL import Image

pytestmark = pytest.mark.cpu


# Opendev magi

# Exercise OpenDev MAGI-2 through the shared storyboard and Agent commands.


API_KEY = 'fixture-opendev-key'
LINKS = [
    {'kind': 'image', 'url': 'https://assets.example.org/image.webp'},
    {'kind': 'video', 'url': 'https://assets.example.org/clip.mp4'},
    {'kind': 'audio', 'url': 'https://assets.example.org/voice.mp3'},
]


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture(scope='module')
def mp4(tmp_path_factory):
    path = tmp_path_factory.mktemp('opendev-magi') / 'output.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=64x64:r=24',
                    '-t', '4', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True)
    return path.read_bytes()


def configured(tmp_path):
    project = new_project(tmp_path)
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', BASE, MODEL, API_KEY, protocol=PROTOCOL)
    return project, model, CreationGeneration(project[0], configs)


@pytest.mark.anyio
async def test_generate_adopt_and_reopen(mp4, tmp_path_factory):
    for source in ['ui', 'agent']:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            await check_generate_adopt_and_reopen(tmp_path, monkeypatch, mp4, source)


async def check_generate_adopt_and_reopen(tmp_path, monkeypatch, mp4, source):
    (projects, pid, session), model, runner = configured(tmp_path)
    assert model['inputRules']['outputResolutions'] == ['1080P']
    assert model['inputRules']['generateAudioOptions'] == [True, False]
    remote_links = LINKS if source == 'agent' else []
    request = command((projects, pid, session), model, prompt='Animate the storyboard',
        parameters={'videoMode': 'reference', 'durationSeconds': 4, 'aspectRatio': '9:16',
                    'generateAudio': False, 'referenceMediaUrls': remote_links})
    dns = socket.getaddrinfo
    monkeypatch.setattr(socket, 'getaddrinfo', lambda host, port, *args, **kwargs:
        [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', port))]
        if host == 'assets.example.org' else dns(host, port, *args, **kwargs))
    events = []

    def wire(call):
        events.append((call.method, call.url.path))
        if call.method == 'POST':
            assert call.url.path == '/miga/v2/generations'
            assert call.headers['authorization'] == f'Bearer {API_KEY}'
            media = [{'type': 'reference_' + link['kind'], link['kind']: {'url': link['url']}}
                     for link in remote_links]
            assert json.loads(call.content) == {
                'model': 'magi-2', 'parts': [{'type': 'text', 'text': 'Animate the storyboard'}, *media],
                'duration': 4, 'aspectRatio': '9:16', 'resolution': '1080p', 'generateAudio': False,
            }
            return httpx.Response(200, json={'id': 'fixture-task'})
        if call.url.path.startswith('/miga/v2/'):
            assert call.url.path == '/miga/v2/generations/fixture-task'
            assert call.headers['authorization'] == f'Bearer {API_KEY}'
            attempts = events.count(('GET', call.url.path))
            if attempts == 1:
                return httpx.Response(200, json={'id': 'fixture-task', 'status': 'processing'})
            if attempts == 2:
                raise httpx.ReadTimeout('simulated status timeout', request=call)
            return httpx.Response(200, json={'id': 'fixture-task', 'status': 'succeeded',
                'output': {'videoUrl': 'https://assets.example.org/result.mp4?fixture=output'}})
        assert call.url.path == '/result.mp4'
        assert call.headers['host'] == 'assets.example.org'
        assert 'authorization' not in call.headers
        return httpx.Response(200, content=mp4)

    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(wire))
    runner.provider.opendev_magi.poll_interval = 0
    runner.provider.opendev_magi.retry_delays = (0,)
    try:
        if source == 'agent':
            tools = AgentTools(projects, runner, runner.configs)
            turn, call_id = uuid4(), 'opendev-magi'
            args = request.model_dump(mode='json', exclude={'commandId', 'projectId'})
            receipt = await tools.execute(pid, turn, session, call_id, 'execute_command', args, [], None)
            assert receipt['status'] == 'accepted', receipt
            assert await tools.execute(pid, turn, session, call_id, 'execute_command', args, [], None) == receipt
        else:
            receipt = await runner.execute(request, session=session)
            assert receipt.status == 'accepted', receipt
        await settled(runner)
        current = projects.snapshot(pid)
        job = current.jobs[-1]
        assert job.status == 'succeeded', job
        assert job.externalTaskId == 'fixture-task' and job.adopted
        assert job.execution.generateAudio is False
        assert [link.model_dump() for link in job.inputSnapshot.spec.parameters.referenceMediaUrls] == remote_links
        assert current.results[-1].jobId == job.id
        assert current.assets[-1].metadata.durationSeconds == 4
        reopened = type(projects)(type(projects.local)(tmp_path)).snapshot(pid)
        assert reopened.jobs == current.jobs and reopened.results == current.results
        assert events == [
            ('POST', '/miga/v2/generations'),
            *[('GET', '/miga/v2/generations/fixture-task')] * 3,
            ('GET', '/result.mp4'),
        ]
    finally:
        await runner.close()


def test_reject_invalid_inputs_before_acceptance(tmp_path_factory):
    for parameters, prompt, code in [
        ({'referenceMediaUrls': [{'kind': 'image', 'url': 'https://127.0.0.1/image.png'}]}, 'Animate', 'opendev_magi_url'),
        ({'referenceMediaUrls': [LINKS[1]] * 6}, 'Animate', 'opendev_magi_reference_count'),
        ({'durationSeconds': 4.5}, 'Animate', 'invalid_input'),
        ({}, 'x' * 15001, 'opendev_magi_prompt'),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        project, model, runner = configured(tmp_path)
        receipt = runner.prepare(command(project, model, prompt=prompt, parameters=parameters), session=project[2])
        assert receipt.status == 'rejected'
        assert receipt.issues[0].code == code
        assert not project[0].snapshot(project[1]).jobs


@pytest.mark.anyio
@pytest.mark.parametrize('protocol', [PROTOCOL, 'sandai_magi'])
async def test_unknown_submission_preserves_job_without_retry(tmp_path, protocol):
    project = new_project(tmp_path)
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', BASE if protocol == PROTOCOL else 'https://api.sandai.cn',
                         MODEL, API_KEY, protocol=protocol)
    runner = CreationGeneration(project[0], configs)
    methods = []

    def timeout(call):
        methods.append(call.method)
        raise httpx.ReadTimeout('simulated submission timeout', request=call)

    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(timeout))
    try:
        receipt = await runner.execute(command(project, model), session=project[2])
        assert receipt.status == 'accepted', receipt
        await settled(runner)
        job = project[0].snapshot(project[1]).jobs[-1]
        assert job.externalTaskId is None and job.errorDetails.category == 'submission_unknown'
        assert job.recovery == 'review' and job.resumeAllowed is False
        assert methods == ['POST']
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_opendev_seedance_preset_reuses_ark_wire(tmp_path, mp4):
    project = new_project(tmp_path)
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', BASE + '/seedance/api/v3', 'doubao-seedance-2-0-260128',
                         API_KEY, protocol='volcengine')
    runner = CreationGeneration(project[0], configs)
    endpoint = '/seedance/api/v3/contents/generations/tasks'
    requests = []

    def wire(call):
        requests.append((call.method, call.url.path))
        if call.method == 'POST':
            assert call.url.path == endpoint
            assert call.headers['authorization'] == f'Bearer {API_KEY}'
            body = json.loads(call.content)
            assert body['content'] == [{'type': 'text', 'text': 'Animate'}]
            assert body['model'] == model['modelId']
            assert type(body['duration']) is int and body['duration'] == 4
            return httpx.Response(200, json={'id': 'seedance-task'})
        if call.url.path == endpoint + '/seedance-task':
            return httpx.Response(200, json={'status': 'succeeded',
                'content': {'video_url': 'https://assets.example.org/result.mp4'}})
        assert call.url.path == '/result.mp4'
        assert 'authorization' not in call.headers
        return httpx.Response(200, content=mp4)

    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(wire), poll_interval=0)
    try:
        request = command(project, model, prompt='Animate',
                          parameters={'durationSeconds': 4, 'aspectRatio': '16:9'})
        receipt = await runner.execute(request, session=project[2])
        assert receipt.status == 'accepted', receipt
        await settled(runner)
        job = project[0].snapshot(project[1]).jobs[-1]
        assert job.status == 'succeeded' and job.adopted
        assert requests == [('POST', endpoint), ('GET', endpoint + '/seedance-task'), ('GET', '/result.mp4')]
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_local_image_upload_bytes_snapshot_and_adoption(mp4, tmp_path_factory):
    for source in ['ui', 'agent']:
        tmp_path = tmp_path_factory.mktemp('case')
        await check_local_image_upload_bytes_snapshot_and_adoption(tmp_path, mp4, source)


async def check_local_image_upload_bytes_snapshot_and_adoption(tmp_path, mp4, source):
    from io import BytesIO

    from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
    from opendirector.infrastructure.generation_results import GenerationResults
    from PIL import Image
    project, model, runner = configured(tmp_path)
    projects, pid, session = project
    model = runner.configs.save('video', BASE, MODEL, '', model['id'], protocol=PROTOCOL,
                               next_labs_token='nlab_fixture_upload')
    stream = BytesIO()
    Image.new('RGB', (320, 180), 'blue').save(stream, 'PNG')
    data = stream.getvalue()
    asset = CreationToolAssets(projects).import_file(str(pid), str(uuid4()), 'local.png', data, session)
    request = command(project, model, prompt='Animate the image', references=[asset['id']],
                      parameters={'videoMode': 'reference', 'durationSeconds': 4, 'referenceMediaUrls': [LINKS[0]]})
    upload_id = str(uuid4())
    public_url = 'https://93.184.216.34/reference.png'
    calls, cache_records = [], []

    def wire(call):
        calls.append((call.method, call.url.path))
        if call.url.host == 'labs.openai-next.com':
            assert call.headers['authorization'] == 'Bearer nlab_fixture_upload'
            if call.url.path == '/v1/uploads':
                assert json.loads(call.content) == {'purpose': 'reference', 'mimeType': 'image/png', 'bytes': len(data)}
                return httpx.Response(201, json={'id': upload_id, 'url': public_url, 'upload': {
                    'method': 'PUT', 'url': 'https://93.184.216.34/upload',
                    'headers': {'Content-Type': 'image/png', 'If-None-Match': '*'}, 'expiresIn': 300}})
            assert call.url.path == f'/v1/uploads/{upload_id}/complete'
            return httpx.Response(200, json={'id': upload_id, 'url': public_url, 'purpose': 'reference',
                'mimeType': 'image/png', 'bytes': len(data), 'status': 'ready', 'createdAt': '2026-12-04T00:00:00Z'})
        if call.method == 'PUT':
            assert 'authorization' not in call.headers and 'cookie' not in call.headers
            assert call.content == data and call.headers['if-none-match'] == '*'
            return httpx.Response(200)
        if call.url.host == 'api.openai-next.com':
            assert call.headers['authorization'] == f'Bearer {API_KEY}'
            if call.method == 'POST':
                current = projects.snapshot(pid).jobs[-1]
                cache_records.append(GenerationResults(runner.directory(pid), str(current.id)).submission())
                parts = json.loads(call.content)['parts']
                assert [part['image']['url'] for part in parts if part['type'] == 'reference_image'] == [public_url, LINKS[0]['url']]
                return httpx.Response(200, json={'id': 'local-image-job'})
            return httpx.Response(200, json={'id': 'local-image-job', 'status': 'succeeded',
                                           'output': {'videoUrl': 'https://93.184.216.34/result.mp4'}})
        assert 'authorization' not in call.headers
        return httpx.Response(200, content=mp4)

    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(wire))
    try:
        if source == 'agent':
            args = request.model_dump(mode='json', exclude={'commandId', 'projectId'})
            receipt = await AgentTools(projects, runner, runner.configs).execute(pid, uuid4(), session, 'local-image', 'execute_command', args, [], None)
            assert receipt['status'] == 'accepted', receipt
        else:
            receipt = await runner.execute(request, session=session)
            assert receipt.status == 'accepted', receipt
        await settled(runner)
        snapshot = projects.snapshot(pid)
        job = snapshot.jobs[-1]
        assert job.status == 'succeeded' and job.adopted, job
        assert str(job.inputSnapshot.references[0].asset.assetId) == asset['id']
        assert 'nlab_fixture_upload' not in snapshot.model_dump_json()
        from opendirector.application.creation.creation_node_versions import available_model
        assert available_model(projects, job.inputSnapshot.model) is not None
        cached = cache_records[0]
        assert cached['uploads'][asset['id']]['status'] == 'ready'
        assert cached['payload']['parts'][1]['image']['url'] == public_url
        assert sum(method == 'PUT' for method, _ in calls) == 1
        assert calls.count(('POST', '/miga/v2/generations')) == 1
        assert type(projects)(type(projects.local)(tmp_path)).snapshot(pid).jobs == snapshot.jobs
        before = list(calls)
        private = runner.configs.resolve(model['id'], 'video')
        private.pop('nextLabsToken')
        async def submitted(identity):
            assert identity == job.externalTaskId
        suffix, result = await runner.provider.opendev_magi.generate(private, runner.task(job), submitted)
        assert suffix == 'mp4' and result == mp4
        assert all(method == 'GET' for method, _ in calls[len(before):])
    finally:
        await runner.close()


def test_local_and_remote_image_limit_rejected_before_job(tmp_path):
    from io import BytesIO

    from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
    from PIL import Image
    project, model, runner = configured(tmp_path)
    projects, pid, session = project
    model = runner.configs.save('video', BASE, MODEL, '', model['id'], protocol=PROTOCOL, next_labs_token='nlab_fixture')
    stream = BytesIO()
    Image.new('RGB', (320, 180)).save(stream, 'PNG')
    asset = CreationToolAssets(projects).import_file(str(pid), str(uuid4()), 'local.png', stream.getvalue(), session)
    request = command(project, model, references=[asset['id']], parameters={
        'videoMode': 'reference', 'referenceMediaUrls': [LINKS[0]] * 10})
    receipt = runner.prepare(request, session=session)
    assert receipt.status == 'rejected' and receipt.issues[0].code == 'opendev_magi_reference_count'
    assert not projects.snapshot(pid).jobs


# Nextlabs upload

# NextLabs ticket, storage and completion boundaries use distinct credentials.


@pytest.mark.anyio
async def test_reject_unsafe_or_unconfirmed_upload_without_repeating(tmp_path_factory):
    for fault in ['private_host', 'credential_header', 'wrong_type', 'completion_failed', 'quota']:
        tmp_path = tmp_path_factory.mktemp('case')
        await check_reject_unsafe_or_unconfirmed_upload_without_repeating(tmp_path, fault)


async def check_reject_unsafe_or_unconfirmed_upload_without_repeating(tmp_path, fault):
    cache = GenerationResults(tmp_path, str(uuid4()))
    record = {'key': 'task', 'uploads': {}}
    identity = str(uuid4())
    calls = []
    def wire(request):
        calls.append((request.method, request.url.path))
        if request.method == 'PUT':
            assert 'authorization' not in request.headers
            return httpx.Response(200)
        if request.url.path.endswith('/complete'):
            return httpx.Response(200, json={'id': identity, 'status': 'pending'})
        if fault == 'quota':
            return httpx.Response(429, json={'error': {'code': 'upload_quota', 'message': 'Daily upload limit'}})
        headers = {'Content-Type': 'image/png', 'If-None-Match': '*'}
        if fault == 'credential_header': headers['Authorization'] = 'Bearer attacker'
        if fault == 'wrong_type': headers['Content-Type'] = 'image/jpeg'
        return httpx.Response(201, json={'id': identity, 'url': 'https://93.184.216.34/image.png', 'upload': {
            'method': 'PUT', 'url': 'https://127.0.0.1/upload' if fault == 'private_host' else 'https://93.184.216.34/upload',
            'headers': headers, 'expiresIn': 300}})
    transport = httpx.MockTransport(wire)
    config = {'nextLabsToken': 'nlab_fixture', 'apiKey': 'model-secret', 'proxyMode': 'direct'}
    with pytest.raises(GenerationError):
        await upload_reference(config, b'fixture-bytes', 'image/png', transport=transport,
                               cache=cache, record=record, asset_id='image')
    count = len(calls)
    with pytest.raises(GenerationError):
        await upload_reference(config, b'fixture-bytes', 'image/png', transport=transport,
                               cache=cache, record=cache.submission(), asset_id='image')
    assert len(calls) == count
    assert sum(method == 'PUT' for method, _ in calls) == (1 if fault == 'completion_failed' else 0)
    assert 'model-secret' not in json.dumps(cache.submission())
    assert 'nlab_fixture' not in json.dumps(cache.submission())


# Reference image orientation

# EXIF-rotated references must be planned from their displayed orientation.


EDGES = {'min': 256, 'max': 5760}


def rotated_jpeg(width, height):
    """A JPEG whose stored pixels are landscape but display upright after EXIF 6."""
    image = Image.new('RGB', (width, height), (120, 90, 60))
    for x in range(0, width, 200):
        for y in range(0, height, 200):
            image.paste((230, 230, 230), (x, y, min(x + 100, width), min(y + 100, height)))
    exif = Image.Exif()
    exif[0x0112] = 6
    buffer = BytesIO()
    image.save(buffer, 'JPEG', quality=92, exif=exif)
    return buffer.getvalue()


def test_the_plan_uses_the_displayed_orientation():
    check_the_plan_uses_the_displayed_orientation()
    check_an_unrotated_image_keeps_its_orientation_in_the_plan()


def check_the_plan_uses_the_displayed_orientation():
    data = rotated_jpeg(6000, 4000)
    normalised = normalize_reference_image(data, 'image/jpeg', 6000, 4000, EDGES, max_bytes=30 << 20)
    assert normalised is not None
    assert (normalised.width, normalised.height) == (3840, 5760)
    with Image.open(BytesIO(normalised.data)) as image:
        assert image.size == (3840, 5760)


def test_a_rotated_image_inside_the_range_is_sent_untouched():
    data = rotated_jpeg(1200, 800)
    assert normalize_reference_image(data, 'image/jpeg', 1200, 800, EDGES, max_bytes=30 << 20) is None


def check_an_unrotated_image_keeps_its_orientation_in_the_plan():
    image = Image.new('RGB', (6336, 2688), (120, 90, 60))
    buffer = BytesIO()
    image.save(buffer, 'PNG')
    normalised = normalize_reference_image(buffer.getvalue(), 'image/png', 6336, 2688, EDGES, max_bytes=30 << 20)
    assert (normalised.width, normalised.height) == (5760, 2444)


@pytest.mark.anyio
async def test_sand_ark_upload_and_agent_generation(tmp_path, mp4):
    from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets

    project = new_project(tmp_path)
    projects, pid, session = project
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', 'https://api.sandai.cn', MODEL, API_KEY, protocol='sandai_magi')
    runner = CreationGeneration(projects, configs)
    png = BytesIO()
    Image.new('RGB', (5504, 3072), 'blue').save(png, 'PNG')
    audio = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440',
                            '-t', '3', '-f', 'wav', 'pipe:1'], capture_output=True, check=True).stdout
    files = [('image', 'png', png.getvalue()), ('audio', 'wav', audio), ('video', 'mp4', mp4)]
    assets = [CreationToolAssets(projects).import_file(str(pid), str(uuid4()), 'sample.' + suffix, data, session)['id']
              for _, suffix, data in files]
    parameters = {'videoMode': 'reference', 'durationSeconds': 4, 'generateAudio': False}
    invalid = command(project, model, references=assets,
                      parameters={**parameters, 'referenceMediaUrls': [LINKS[2]] * 5})
    rejected = runner.prepare(invalid, session=session)
    assert rejected.status == 'rejected' and rejected.issues[0].code == 'higgsfield_reference_count'
    assert not projects.snapshot(pid).jobs
    request = command(project, model, prompt='  ', references=assets,
                      parameters={**parameters, 'referenceMediaUrls': [LINKS[0]]})
    uploads, submissions = [], []
    first_id = 9123456789012345678

    def wire(call):
        if call.url.path == '/result.mp4':
            assert 'authorization' not in call.headers
            return httpx.Response(200, content=mp4)
        assert call.url.host == 'api.sandai.cn' and call.headers['authorization'] == f'Bearer {API_KEY}'
        if call.url.path == '/v1/assets':
            kind, suffix, data = files[len(uploads)]
            assert call.method == 'POST' and call.headers['content-type'].startswith('multipart/form-data;')
            if kind == 'image':
                body = call.content.split(b'\r\n\r\n', 1)[1].rsplit(b'\r\n--', 1)[0]
                with Image.open(BytesIO(body)) as sent:
                    sent.load()
                    assert 15_900_000 < sent.width * sent.height <= 16_000_000
                    assert abs(sent.width / sent.height - 5504 / 3072) < .002
                    assert sent.format == 'PNG' and b'filename="reference.png"' in call.content
            else:
                assert f'name="file"; filename="reference.{suffix}"'.encode() in call.content and data in call.content
            identity = first_id + len(uploads)
            uploads.append({'type': kind + '_url', 'role': 'reference_' + kind,
                            kind + '_url': {'url': f'asset://{identity}'}})
            return httpx.Response(200, json={'id': identity})
        if call.method == 'POST':
            assert call.url.path == '/compatible/ark/api/v3/contents/generations/tasks'
            submissions.append(json.loads(call.content))
            return httpx.Response(200, json={'id': '123'})
        assert call.url.path == '/compatible/ark/api/v3/contents/generations/tasks/123'
        return httpx.Response(200, json={'id': '123', 'status': 'succeeded',
                                        'content': {'video_url': 'https://93.184.216.34/result.mp4'}})

    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(wire))
    try:
        args = request.model_dump(mode='json', exclude={'commandId', 'projectId'})
        receipt = await AgentTools(projects, runner, configs).execute(pid, uuid4(), session, 'sand', 'execute_command', args, [], None)
        assert receipt['status'] == 'accepted', receipt
        await settled(runner)
        job = projects.snapshot(pid).jobs[-1]
        assert job.status == 'succeeded' and job.adopted and job.externalTaskId == '123', job
        assert len(uploads) == 3
        assert runner.store.asset(str(pid), assets[0])[0] == png.getvalue()
        assert submissions == [{'model': 'magi-2', 'duration': 4, 'resolution': '1080p', 'ratio': '16:9',
                                'generate_audio': False, 'content': [*uploads,
                                    {'type': 'image_url', 'role': 'reference_image', 'image_url': {'url': LINKS[0]['url']}}]}]
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('status', [400, 422, 503])
async def test_sand_creation_error_does_not_accept_an_id(tmp_path, status):
    project = new_project(tmp_path)
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', 'https://api.sandai.cn', MODEL, API_KEY, protocol='sandai_magi')
    runner = CreationGeneration(project[0], configs)
    calls = []

    def wire(call):
        calls.append((call.method, call.url.path))
        if call.method == 'POST':
            assert json.loads(call.content)['content'] == [{'type': 'text', 'text': 'A sunrise'}]
            return httpx.Response(status, json={'code': 'invalid_parameter', 'details': {'generation_id': '789'}})
        return httpx.Response(200, json={'id': '789', 'status': 'failed', 'error': {'code': 'material_duration_unsupported'}})

    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(wire))
    try:
        receipt = await runner.execute(command(project, model, prompt='A sunrise'), session=project[2])
        assert receipt.status == 'accepted'
        await settled(runner)
        job = project[0].snapshot(project[1]).jobs[-1]
        assert job.externalTaskId is None and not job.adopted
        assert calls == [('POST', '/compatible/ark/api/v3/contents/generations/tasks')]
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_sand_ark_frames_preserve_roles_and_resume_polling(tmp_path, mp4):
    from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets

    project = new_project(tmp_path)
    projects, pid, session = project
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', 'https://api.sandai.cn', MODEL, API_KEY, protocol='sandai_magi')
    runner = CreationGeneration(projects, configs)
    assets, images = [], []
    for color in ('red', 'blue'):
        image = BytesIO()
        Image.new('RGB', (320, 180), color).save(image, 'PNG')
        images.append(image.getvalue())
        assets.append(CreationToolAssets(projects).import_file(str(pid), str(uuid4()), color + '.png', images[-1], session)['id'])
    params = {'videoMode': 'first_frame', 'durationSeconds': 6, 'aspectRatio': '9:16', 'generateAudio': False}
    for roles, links in [(['reference'], []), (['last_frame'], []), (['first_frame', 'reference'], []), (['first_frame'], LINKS)]:
        invalid = command(project, model, references=assets[:len(roles)], roles=roles,
                          parameters={**params, 'referenceMediaUrls': links})
        receipt = runner.prepare(invalid, session=session)
        assert receipt.status == 'rejected' and receipt.issues[0].code == 'sandai_mode'
        assert not projects.snapshot(pid).jobs
    request = command(project, model, references=assets, roles=['last_frame', 'first_frame'], prompt='', parameters=params)
    endpoint = '/compatible/ark/api/v3/contents/generations/tasks'
    calls = []

    def wire(call):
        calls.append((call.method, call.url.path))
        if call.url.path == '/result.mp4':
            assert 'authorization' not in call.headers
            return httpx.Response(200, content=mp4)
        assert call.url.host == 'api.sandai.cn' and call.headers['authorization'] == f'Bearer {API_KEY}'
        if call.url.path == '/v1/assets':
            assert any(image in call.content for image in images)
            return httpx.Response(200, json={'id': 101 if images[0] in call.content else 102})
        if call.method == 'POST':
            assert json.loads(call.content) == {
                'model': 'magi-2', 'duration': 6, 'ratio': '9:16', 'resolution': '1080p', 'generate_audio': False,
                'content': [{'type': 'image_url', 'role': 'first_frame', 'image_url': {'url': 'asset://102'}},
                            {'type': 'image_url', 'role': 'last_frame', 'image_url': {'url': 'asset://101'}}]}
            return httpx.Response(200, json={'id': '456'})
        if calls.count(('GET', endpoint + '/456')) == 1:
            raise httpx.ReadTimeout('poll interrupted', request=call)
        return httpx.Response(200, json={'id': '456', 'status': 'succeeded',
                                        'content': {'video_url': 'https://93.184.216.34/result.mp4'}})

    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(wire))
    runner.provider.sandai_magi.retry_delays = (0,)
    try:
        args = request.model_dump(mode='json', exclude={'commandId', 'projectId'})
        receipt = await AgentTools(projects, runner, configs).execute(pid, uuid4(), session, 'frames', 'execute_command', args, [], None)
        assert receipt['status'] == 'accepted', receipt
        await settled(runner)
        job = projects.snapshot(pid).jobs[-1]
        assert job.status == 'succeeded' and job.adopted, job
        assert job.adapterParameters['arkFrames'] == {'first_frame': assets[1], 'last_frame': assets[0]}
        assert calls == [('POST', '/v1/assets')] * 2 + [('POST', endpoint)] + [('GET', endpoint + '/456')] * 2 + [('GET', '/result.mp4')]
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_sand_audio_link_alone_is_media_but_empty_request_is_rejected(tmp_path, mp4, monkeypatch):
    project = new_project(tmp_path)
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', 'https://api.sandai.cn', MODEL, API_KEY, protocol='sandai_magi')
    runner = CreationGeneration(project[0], configs)
    params = {'videoMode': 'reference'}
    rejected = runner.prepare(command(project, model, prompt='', parameters=params), session=project[2])
    assert rejected.status == 'rejected' and not project[0].snapshot(project[1]).jobs
    endpoint = '/compatible/ark/api/v3/contents/generations/tasks'
    calls = []
    def lookup(host, port, **kwargs):
        assert host == 'cdn.sandai.cn'
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', port))]
    monkeypatch.setattr(socket, 'getaddrinfo', lookup)

    def wire(call):
        calls.append((call.method, call.url.path))
        if call.method == 'POST':
            assert json.loads(call.content)['content'] == [
                {'type': 'audio_url', 'role': 'reference_audio', 'audio_url': {'url': LINKS[2]['url']}}]
            return httpx.Response(200, json={'id': '123'})
        if call.url.path == '/signed.mp4':
            assert call.url.host == '93.184.216.34' and 'authorization' not in call.headers
            assert call.headers['host'] == call.extensions['sni_hostname'] == 'cdn.sandai.cn'
            return httpx.Response(302, headers={'location': 'https://93.184.216.34/result.mp4'})
        if call.url.path == '/result.mp4':
            assert 'authorization' not in call.headers
            return httpx.Response(200, content=mp4)
        return httpx.Response(200, json={'id': '123', 'status': 'succeeded',
                                        'content': {'video_url': 'https://cdn.sandai.cn/signed.mp4'}})

    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(wire))
    try:
        request = command(project, model, prompt='', parameters={**params, 'referenceMediaUrls': [LINKS[2]]})
        receipt = await runner.execute(request, session=project[2])
        assert receipt.status == 'accepted', receipt
        await settled(runner)
        job = project[0].snapshot(project[1]).jobs[-1]
        assert job.status == 'succeeded' and job.adopted and job.adapterParameters['sandApi'] == 'ark'
        assert calls == [('POST', endpoint), ('GET', endpoint + '/123'), ('GET', '/signed.mp4'), ('GET', '/result.mp4')]
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_sand_existing_native_task_polls_without_new_submission(tmp_path, mp4):
    calls = []

    def wire(call):
        calls.append((call.method, call.url.path))
        if call.url.path == '/result.mp4':
            return httpx.Response(200, content=mp4)
        return httpx.Response(200, json={'id': '789', 'status': 'succeeded',
                                        'output': {'videoUrl': 'https://93.184.216.34/result.mp4'}})

    provider = GenerationProviders(None, httpx.MockTransport(wire)).sandai_magi
    config = dict(kind='video', modelId=MODEL, url='https://api.sandai.cn', protocol='sandai_magi', apiKey=API_KEY)
    task = dict(kind='video', externalTaskId='789', parameters={'referenceMediaUrls': []})
    assert await provider.generate(config, task, None) == ('mp4', mp4)
    assert calls == [('GET', '/v2/generations/789'), ('GET', '/result.mp4')]


@pytest.mark.anyio
@pytest.mark.parametrize('identity', [{}, {'id': '999'}])
async def test_sand_poll_requires_matching_identity(identity):
    calls = []

    def wire(call):
        calls.append(call.url.path)
        return httpx.Response(200, json={**identity, 'status': 'succeeded',
                                        'content': {'video_url': 'https://93.184.216.34/result.mp4'}})

    provider = GenerationProviders(None, httpx.MockTransport(wire)).sandai_magi
    config = dict(kind='video', modelId=MODEL, url='https://api.sandai.cn', protocol='sandai_magi', apiKey=API_KEY)
    with pytest.raises(GenerationError):
        await provider.generate(config, dict(kind='video', externalTaskId='789', parameters={'sandApi': 'ark'}), None)
    assert calls == ['/compatible/ark/api/v3/contents/generations/tasks/789']


@pytest.mark.anyio
async def test_sand_proxy_tunnels_to_checked_address_and_rechecks_redirect(monkeypatch):
    targets = []

    async def proxy(reader, writer):
        targets.append((await reader.readline()).split()[1])
        writer.write(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n')
        await writer.drain()
        writer.close()

    url = 'https://cdn.sandai.cn/video.mp4'
    config = dict(kind='video', modelId=MODEL, url='https://api.sandai.cn', protocol='sandai_magi', apiKey=API_KEY)
    monkeypatch.setattr('opendirector.integrations.http_settings._lookup', lambda host, port: ['93.184.216.34'])
    async with await asyncio.start_server(proxy, '127.0.0.1', 0) as server:
        monkeypatch.setenv('https_proxy', f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}')
        monkeypatch.setenv('no_proxy', '')
        provider = GenerationProviders(None).sandai_magi
        provider.retry_delays = ()
        with pytest.raises(GenerationError):
            await provider.resume_result(config, 'mp4', url)
    assert targets == [b'93.184.216.34:443']

    def redirect(call):
        assert call.url.host == '93.184.216.34'
        return httpx.Response(302, headers={'location': 'https://127.0.0.1/private'})

    provider = GenerationProviders(None, httpx.MockTransport(redirect)).sandai_magi
    with pytest.raises(GenerationError):
        await provider.resume_result(config, 'mp4', url)


@pytest.mark.anyio
@pytest.mark.parametrize('mode,roles,labels', [
    ('reference', ['reference', 'reference'], ('image 1', 'image 2')),
    ('first_frame', ['first_frame', 'last_frame'], ('last_frame', 'first_frame')),
])
async def test_sand_prompt_uses_wire_order_and_frame_roles(tmp_path, mode, roles, labels):
    from generation_helpers import send, ver
    from test_creation_canvas_service import text_material
    from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
    from opendirector.domain.creation.commands import parse_command

    project = new_project(tmp_path)
    projects, pid, session = project
    source, _ = text_material(project, text='sunrise')
    configs = ModelConfigs(tmp_path)
    model = configs.save('video', 'https://api.sandai.cn', MODEL, API_KEY, protocol='sandai_magi')
    runner = CreationGeneration(projects, configs)
    assets, images, payloads = [], [], []
    for color in ('red', 'blue'):
        image = BytesIO()
        Image.new('RGB', (320, 180), color).save(image, 'PNG')
        images.append(image.getvalue())
        assets.append(CreationToolAssets(projects).import_file(str(pid), str(uuid4()), color + '.png', images[-1], session)['id'])
    command(project, model, references=assets, roles=roles, parameters={'videoMode': mode})
    snapshot = projects.snapshot(pid)
    target, spec = snapshot.canvasItems[-1], snapshot.generationSpecs[-1]
    first, second = [r.id for r in snapshot.references if r.targetSpecId == spec.id]
    text = uuid4()
    assert send(projects, pid, 'reference.add', session=session, versions=[ver('canvas_item', target), ver('generation_spec', spec)],
                reference=dict(id=text, projectId=pid, order=2, binding='follow_current', source=dict(id=source.id),
                               targetSpecId=spec.id)).status == 'applied'
    spec = projects.snapshot(pid).generationSpecs[-1]
    content = [dict(type='reference', referenceId=second), dict(type='text', text=' to '),
               dict(type='reference', referenceId=first), dict(type='reference', referenceId=text)]
    assert send(projects, pid, 'generationSpec.setPrompt', session=session, versions=[ver('generation_spec', spec)],
                specId=spec.id, prompt=' to ', promptContent=content).status == 'applied'
    snapshot = projects.snapshot(pid)
    target, spec = snapshot.canvasItems[-1], snapshot.generationSpecs[-1]
    request = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('generation_spec', spec), ver('canvas_item', target)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))

    def wire(call):
        if call.url.path == '/v1/assets':
            return httpx.Response(200, json={'id': 101 if images[0] in call.content else 102})
        payloads.append(json.loads(call.content)['content'])
        return httpx.Response(400, json={'error': {'code': 'InvalidParameter'}})

    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(wire))
    try:
        receipt = await runner.execute(request, session=session)
        assert receipt.status == 'accepted', receipt
        await settled(runner)
        sent, = payloads
        assert sent[0]['text'] == f'[{labels[0]}] to [{labels[1]}][text 1]\n[text 1] sunrise'
        expected = ['asset://102', 'asset://101'] if mode == 'reference' else ['asset://101', 'asset://102']
        assert [part['image_url']['url'] for part in sent[1:]] == expected
        if mode == 'reference':
            task = runner.task(projects.snapshot(pid).jobs[-1])
            task['referenceIds'].reverse()
            prepared = runner.provider.sandai_magi.prepare_inputs(str(pid), task, configs.resolve(model['id'], 'video'))
            assert prepared['prompt'] == '[image 2] to [image 1][text 1]\n[text 1] sunrise'
    finally:
        await runner.close()

"""RunningHub OpenAPI v2 wire contracts with real frame bytes and synthetic HTTP."""
import base64
from io import BytesIO
import json
from unittest.mock import AsyncMock

import httpx
from PIL import Image
import pytest

from opendirector.domain.generation import GenerationError
from opendirector.domain.projects import ProjectError
from opendirector.domain.providers import runninghub_models as rh
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.model_capabilities import read_service_models
from opendirector.integrations.providers import GenerationProviders


pytestmark = pytest.mark.cpu
CONFIG = dict(kind='video', url='https://www.runninghub.cn/openapi/v2', modelId='kling-v4.5-preview',
              protocol='runninghub', apiKey='fixture-only-key', authMode='bearer', connectionType='api')
VIDEO = 'https://93.184.216.34/result.mp4'


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_preset_and_saved_capabilities(tmp_path):
    models = await read_service_models(CONFIG, httpx.MockTransport(lambda _: pytest.fail('Unexpected probe')))
    configs = ModelConfigs(tmp_path)
    saved = configs.save('video', CONFIG['url'], CONFIG['modelId'], CONFIG['apiKey'], protocol='runninghub')
    rules = saved['inputRules']
    assert models == [{'id': CONFIG['modelId'], 'videoCapabilities': rules['videoCapabilities']}]
    assert rules['frameRoles'] == ['first_frame', 'last_frame']
    assert rules['videoCapabilities']['outputs'] == [
        {'resolution': label, 'durations': list(range(3, 46))} for label in ('480P', '1080P')]
    with pytest.raises(ProjectError):
        configs.save('video', CONFIG['url'], CONFIG['modelId'], '', protocol='runninghub', auth_mode='none')
    with pytest.raises(ProjectError):
        configs.save('video', 'https://other.example.com', CONFIG['modelId'], CONFIG['apiKey'], protocol='runninghub')
    with pytest.raises(ProjectError):
        configs.save('video', CONFIG['url'], 'kling-4.0', CONFIG['apiKey'], protocol='runninghub')
    with pytest.raises(ProjectError):
        configs.save('video', CONFIG['url'], CONFIG['modelId'], CONFIG['apiKey'], protocol='runninghub',
                     video_capabilities={'outputs': [{'resolution': '720P', 'durations': [5]}]})


@pytest.mark.parametrize('duration', [2, 45.5, 46, True])
def test_invalid_duration(duration):
    with pytest.raises(ProjectError) as error:
        rh.runninghub_parameters(CONFIG, dict(durationSeconds=duration), False)
    assert error.value.code == 'runninghub_output'


def test_invalid_frames_rejected_before_submit():
    provider = GenerationProviders(Frames(fmt='JPEG'))
    with pytest.raises(ProjectError) as error:
        provider.prepare_inputs('project', request(['first_frame', 'first_frame']), CONFIG)
    assert error.value.code == 'runninghub_frames'
    provider.store.images['first_frame'] = provider.store.images['first_frame'][:-10]
    with pytest.raises(ProjectError) as error:
        provider.prepare_inputs('project', request(['first_frame']), CONFIG)
    assert error.value.code == 'kling_image'


def test_prompt_budget_and_optional_image_prompt():
    limit = '我' * 11000 + 'a' * 26000
    rh.validate_runninghub_prompt(limit, False)
    rh.validate_runninghub_prompt('', True)
    for invalid in [limit + 'a', 'a' * 52001, '中' * 22001, '  ']:
        with pytest.raises(ProjectError) as error:
            rh.validate_runninghub_prompt(invalid, False)
        assert error.value.code == 'runninghub_prompt'


class Frames:
    def __init__(self, size=(640, 320), fmt='PNG'):
        self.images = {}
        for key in ('first_frame', 'last_frame'):
            output = BytesIO()
            Image.new('RGB', size, 'blue' if key == 'first_frame' else 'red').save(output, fmt)
            self.images[key] = output.getvalue()

    def asset(self, project_id, asset_id):
        return self.images[asset_id], dict(id=asset_id, name=asset_id, fingerprint=asset_id, type='image/png')


def request(roles=()):
    params = rh.runninghub_parameters(CONFIG, dict(durationSeconds=45 if roles else 3, resolution='480P',
                                                  aspectRatio='4:3'), bool(roles))
    return dict(projectId='project', kind='video', prompt='' if roles else 'clouds', parameters=params,
                referenceIds=list(roles), referenceRoles=[dict(assetId=role, role=role) for role in roles])


@pytest.mark.parametrize('size,fmt', [((299, 300), 'PNG'), ((300, 751), 'JPEG'), ((300, 300), 'GIF')])
def test_invalid_images_rejected_before_submit(size, fmt):
    provider = GenerationProviders(Frames(size, fmt))
    with pytest.raises(ProjectError) as error:
        provider.prepare_inputs('project', request(['last_frame']), CONFIG)
    assert error.value.code == 'kling_image'


@pytest.mark.anyio
@pytest.mark.parametrize('roles', [[], ['first_frame'], ['last_frame'], ['last_frame', 'first_frame'], ['draft']])
async def test_submissions_and_results(roles):
    frames = Frames()
    task = request(roles)
    expected = {'resolution': '480p', 'watermark': False, 'duration': '45' if roles else '3'}
    if roles == ['draft']:
        route = 'draft-to-video'
        task['parameters'] = dict(operation='draft', sourceTaskId='old-id', watermark=True)
        expected = {'taskId': 'old-id', 'watermark': True}
    elif roles:
        route = 'image-to-video'
        for role in roles:
            key = 'firstImageUrl' if role == 'first_frame' else 'lastImageUrl'
            expected[key] = 'data:image/png;base64,' + base64.b64encode(frames.images[role]).decode()
    else:
        route = 'text-to-video'
        expected.update(prompt='clouds', aspectRatio='4:3')
    events = []
    submitted, ready = AsyncMock(), AsyncMock()

    def respond(req):
        events.append(req.method)
        if req.method == 'GET':
            assert str(req.url) == VIDEO and 'authorization' not in req.headers
            ready.assert_awaited_once_with('mp4', VIDEO)
            return httpx.Response(200, content=b'fixture')
        assert req.headers['authorization'] == 'Bearer fixture-only-key'
        body = json.loads(req.content)
        if req.url.path.endswith('/query'):
            submitted.assert_awaited_once_with('new-id')
            assert str(req.url) == CONFIG['url'] + '/query' and body == {'taskId': 'new-id'}
            if len(events) == 2:
                return httpx.Response(200, json={'status': 'RUNNING', **body})
            return httpx.Response(200, json={'status': 'SUCCESS', **body, 'results': [
                {'outputType': 'png'}, {'outputType': 'mp4', 'url': VIDEO}]})
        assert str(req.url) == CONFIG['url'] + '/kling-v4.5-preview/' + route
        assert body == expected
        return httpx.Response(200, json={'status': 'QUEUED', 'taskId': 'new-id'})

    providers = GenerationProviders(frames, httpx.MockTransport(respond), poll_interval=0)
    assert await providers.generate(CONFIG, task, submitted, result_ready=ready) == ('mp4', b'fixture')
    assert task['runningHubSucceededAt'] and events == ['POST', 'POST', 'POST', 'GET']


@pytest.mark.anyio
@pytest.mark.parametrize('failure', ['timeout', 'invalid-id', 'invalid-status', 'gateway'])
async def test_unknown_submission_does_not_repost(failure):
    calls = []

    def respond(req):
        calls.append(req)
        if failure == 'timeout':
            raise httpx.ReadTimeout('fixture')
        if failure == 'gateway':
            return httpx.Response(502)
        return httpx.Response(200, json={'status': 'RUNNING' if failure == 'invalid-id' else 'UNKNOWN',
                                         'taskId': CONFIG['apiKey'] if failure == 'invalid-id' else 'abc'})

    with pytest.raises(GenerationError) as error:
        await GenerationProviders(None, httpx.MockTransport(respond)).generate(CONFIG, request(), AsyncMock())
    assert error.value.details.category == 'submission_unknown'
    assert len(calls) == 1 and CONFIG['apiKey'] not in str(error.value.details)


@pytest.mark.anyio
@pytest.mark.parametrize('task_id', ['old-id', 'other-id'])
async def test_resume_only_queries_original_id_and_checks_terminal_evidence(task_id):
    def respond(req):
        assert req.url.path == '/openapi/v2/query' and json.loads(req.content) == {'taskId': 'old-id'}
        return httpx.Response(200, json=dict(status='FAILED', taskId=task_id, errorCode='1501',
                                              errorMessage=CONFIG['apiKey']))

    provider = GenerationProviders(None, httpx.MockTransport(respond))
    submitted = AsyncMock()
    with pytest.raises(GenerationError) as error:
        await provider.generate(CONFIG, {**request(), 'externalTaskId': 'old-id'}, submitted)
    submitted.assert_not_awaited()
    details = error.value.details
    assert details.providerStatus == ('failed' if task_id == 'old-id' else None)
    assert CONFIG['apiKey'] not in str(details)


@pytest.mark.anyio
async def test_download_refuses_private_targets():
    providers = GenerationProviders(None, httpx.MockTransport(lambda _: pytest.fail('private request')))
    with pytest.raises(GenerationError) as error:
        await providers.resume_result(CONFIG, 'mp4', 'https://127.0.0.1/private')
    assert error.value.details.stage == 'download'

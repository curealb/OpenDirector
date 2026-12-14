import asyncio
import base64
from email.parser import BytesParser
from email.policy import default
import io
import json
from pathlib import Path
import shutil
import subprocess
import threading
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.application.providers.model_availability import ModelAvailability
from generation_helpers import new_project, command as generation_command, prepared as prepare_command, tasks
from opendirector.domain.input_rules import input_rules
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.generation import H3Segment
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.providers import GenerationProviders
from opendirector.integrations.capability_probe import CapabilityProbe
from opendirector.integrations.vllm_omni import VllmOmniGeneration, generation_fields, video_frame_parameters
from opendirector.integrations.volcengine import VolcengineGeneration
from test_model_availability import document
from test_creation_canvas_service import send, ver
from opendirector_api.main import create_app
from opendirector_api.localization import localized_error_for_language


pytestmark = pytest.mark.cpu

H3 = {'protocol': 'vllm_omni', 'kind': 'video', 'url': 'http://gpu-box:8000/v1', 'modelId': 'MiniMaxAI/MiniMax-H3', 'apiKey': 'token'}


def png():
    out = io.BytesIO()
    Image.new('RGB', (16, 12)).save(out, 'PNG')
    return out.getvalue()


def data_uri(data, mime):
    return f'data:{mime};base64,' + base64.b64encode(data).decode()


def multipart(request):
    request.read()
    message = BytesParser(policy=default).parsebytes(
        b'Content-Type: ' + request.headers['content-type'].encode() + b'\r\n\r\n' + request.content)
    fields, files = {}, []
    for part in message.iter_parts():
        name = part.get_param('name', header='content-disposition')
        if part.get_filename():
            files.append((name, part.get_filename(), part.get_content_type()))
        else:
            fields[name] = part.get_content()
    return fields, files


def test_h3_profile_follows_the_served_model_on_any_host():
    rules = input_rules(H3)
    assert rules['profile'] == 'vllm-omni-h3' and rules['videoModes'] == ['first_frame', 'reference', 'continuation']
    # The continuation source is cached server-side, never uploaded: no video references.
    assert rules['maxVideos'] == 0 and 'video' in rules['allowedKinds']
    assert input_rules({**H3, 'url': 'https://example.test/omni/v1', 'modelId': 'MiniMax-H3'})['profile'] == 'vllm-omni-h3'
    assert input_rules({**H3, 'modelId': 'MiniMaxAI/MiniMax-H3-Turbo'})['profile'] == 'standard-video'
    assert input_rules({**H3, 'protocol': 'volcengine'})['profile'] == 'compatible'
    assert input_rules({**H3, 'kind': 'image'})['profile'] == 'compatible'
    providers = GenerationProviders(None)
    assert providers._profile_adapter(H3) is providers.vllm_omni
    assert providers._profile_adapter({**H3, 'protocol': 'vllm_omni'}) is providers.vllm_omni
    # Other vLLM-Omni video models keep the FastH3 profile and the protocol adapters.
    fasth3 = {**H3, 'modelId': 'FastH3-Omni', 'protocol': 'vllm_omni'}
    assert input_rules(fasth3)['profile'] == 'fasth3-omni' and providers._profile_adapter(fasth3) is None
    assert providers._profile_adapter({**H3, 'url': 'https://ark.cn-beijing.volces.com/api/plan/v3', 'modelId': 'doubao-seedance-2.0'}) is None


@pytest.mark.parametrize('seconds,frames', [(4, 96), (107 / 24, 107), (4.5, 108), (5, 120), (10, 240), (14.375, 345), (15, 360), (124.5 / 24, 124)])
def test_seconds_convert_to_requested_frames(seconds, frames):
    assert video_frame_parameters(seconds) == {'fps': 24, 'num_frames': frames}


def prepared(images=(), audios=(), continue_from=None, size=None):
    return {'prompt': '画面', 'images': list(images), 'audios': list(audios), 'continueFrom': continue_from, 'continueSize': size}


@pytest.mark.parametrize('mode,refs,extra,files', [
    ('first_frame', prepared(), {'task': 't2va', 'aspect_ratio': '9:16'}, []),
    ('first_frame', prepared([data_uri(png(), 'image/png')]), {'task': 'fl2va'}, [('input_reference', 'first_frame.png', 'image/png')]),
    ('reference', prepared([data_uri(png(), 'image/png')], [data_uri(b'ID3', 'audio/mpeg')]), {'task': 'ref2va'},
     [('input_references', 'image_1.png', 'image/png'), ('input_references', 'audio_1.mp3', 'audio/mpeg')]),
    ('continuation', prepared([data_uri(png(), 'image/png')], continue_from='video_gen_a', size=(1344, 768)),
     {'task': 'ref2va', 'continue_from': 'video_gen_a'}, [('input_references', 'image_1.png', 'image/png')]),
])
def test_request_form_per_mode(mode, refs, extra, files):
    task = {'videoMode': mode, 'parameters': {'duration': 5, 'ratio': '9:16'}}
    fields, uploads = VllmOmniGeneration(None).form(H3, task, refs)
    assert json.loads(fields['extra_params']) == extra
    assert fields['model'] == 'MiniMaxAI/MiniMax-H3' and fields['fps'] == '24'
    assert [(name, upload[0], upload[2]) for name, upload in uploads] == files
    assert fields['num_frames'] == '120' and 'quality' not in fields
    assert fields.get('size') == ('1344x768' if mode == 'continuation' else None)


class FakeOmni:
    """The async /v1/videos job API with a per-server latent cache of finished jobs."""

    def __init__(self, video):
        self.video, self.jobs, self.posts, self.cached = video, {}, [], set()

    def __call__(self, request):
        assert request.headers['authorization'] == 'Bearer token'
        path = request.url.path
        if request.method == 'POST' and path == '/v1/videos':
            fields, files = multipart(request)
            extra = json.loads(fields['extra_params'])
            self.posts.append((fields, files))
            if 'continue_from' in extra and extra['continue_from'] not in self.cached:
                return httpx.Response(400, json={'detail': f"continue_from video {extra['continue_from']!r} is unknown or has not completed."})
            job = f'video_gen_{len(self.posts)}'
            self.jobs[job] = 0
            return httpx.Response(200, json={'id': job, 'status': 'queued'})
        job = path.split('/')[3]
        if path.endswith('/content'):
            return httpx.Response(200, content=self.video)
        if request.method == 'DELETE':
            return httpx.Response(200, json={'id': job, 'deleted': True})
        self.jobs[job] += 1
        if self.jobs[job] < 2:
            return httpx.Response(200, json={'id': job, 'status': 'in_progress'})
        self.cached.add(job)
        return httpx.Response(200, json={'id': job, 'status': 'completed'})


@pytest.fixture
def project(tmp_path):
    store, pid, session = new_project(tmp_path, '接续测试')
    return store, {'id': str(pid)}, session, CreationToolAssets(store)


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='media fixtures require ffmpeg')
def test_canvas_continues_a_previous_h3_clip_by_its_job_id(project, tmp_path):
    store, value, session, canvas = project
    clip = tmp_path / 'clip.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=64x48:d=0.5', '-f', 'lavfi', '-i', 'sine=d=0.5',
                    '-shortest', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(clip)], check=True)
    server = FakeOmni(clip.read_bytes())
    configs = ModelConfigs(store.local.repository)
    config = configs.save('video', H3['url'], H3['modelId'], 'token', connection_type='self_hosted', protocol='vllm_omni', auth_mode='bearer')
    declaration = document('video_generation', 'text_to_video', '/v1/videos', 'video', model=H3['modelId'])
    operation = declaration['models'][0]['operations']['video_generation']
    operation['profiles'].append({'id': 'video_to_video', 'support': 'unsupported'})
    probe = CapabilityProbe(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=declaration)))
    availability = ModelAvailability(configs, probe)

    async def generate(inputs):
        parameters = dict(videoMode=inputs['videoMode'])
        task, pinned, private = prepare_command(manager, (store, value['id'], session), config,
            prompt=inputs['prompt'], parameters=parameters, references=inputs['referenceIds'])
        manager._launch(task, pinned, private)
        await asyncio.gather(*(job.future for job in manager.jobs.values()))
        return tasks(manager, value['id'])[-1]

    async def run():
        nonlocal manager
        manager = CreationGeneration(store, configs, availability=availability)
        manager.provider = GenerationProviders(manager.store, httpx.MockTransport(server), poll_interval=0)
        first = await generate({'prompt': '灯塔在黄昏亮起', 'referenceIds': [], 'videoMode': 'first_frame'})
        assert first['status'] == 'succeeded' and first['externalTaskId'] == 'video_gen_1', (first['error'], first['errorDetails'])
        assert json.loads(server.posts[0][0]['extra_params']) == {'task': 't2va', 'aspect_ratio': '16:9'}

        # The public command API cannot accept a cached continuation on a
        # globally disabled endpoint, even without a declared input profile.
        declaration['routes'][0]['exposure'] = 'disabled'
        command = generation_command((store, value['id'], session), config,
            prompt='关闭接口时接续', parameters={'videoMode': 'continuation'}, references=[first['assetId']])
        api_probe = CapabilityProbe(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=declaration)))
        try:
            app = create_app(store.local, generation_provider=manager.provider, capability_probe=api_probe)
            with TestClient(app, headers={'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}) as client:
                response = client.post(f"/api/creation/projects/{value['id']}/commands", json=command.model_dump(mode='json'))
                assert response.status_code == 200, response.text
                receipt = response.json()
                assert receipt['status'] == 'rejected', receipt
                assert receipt['issues'][0]['code'] == 'capability_unavailable'
            assert len(store.snapshot(value['id']).jobs) == len(server.posts) == 1
        finally:
            api_probe.close()
        declaration['routes'][0]['exposure'] = 'enabled'

        # A fresh deployment pause still prevents a continuation on /videos.
        operation['execution']['state'] = 'paused'
        availability.refresh([config['id']], manual=True)
        with pytest.raises(ProjectError, match='服务已暂停'):
            await generate({'prompt': '暂停期间接续', 'referenceIds': [first['assetId']], 'videoMode': 'continuation'})
        assert len(store.snapshot(value['id']).jobs) == len(server.posts) == 1
        operation['execution']['state'] = 'unpaused'
        availability.refresh([config['id']], manual=True)

        second = await generate({'prompt': '光束扫过海面', 'referenceIds': [first['assetId']], 'videoMode': 'continuation'})
        assert second['status'] == 'succeeded' and second['videoMode'] == 'continuation', (second['error'], second['errorDetails'])
        fields, files = server.posts[1]
        assert json.loads(fields['extra_params']) == {'task': 't2va', 'continue_from': 'video_gen_1'}
        assert (fields['size'], fields['num_frames']) == ('64x48', '120') and files == []
        reference = store.snapshot(value['id']).jobs[-1].inputSnapshot.references[0]
        assert reference.role == 'continuation' and reference.transmission == 'latent'
        assert str(reference.asset.assetId) == first['assetId']

        # The server lost its cache (e.g. restarted): the failure is explicit, not a silent new clip.
        server.cached.clear()
        third = await generate({'prompt': '海浪拍岸', 'referenceIds': [second['assetId']], 'videoMode': 'continuation'})
        assert third['status'] == 'failed' and '接续缓存' in third['errorDetails']['message']

        uploaded = canvas.import_file(value['id'], str(uuid4()), 'upload.mp4', clip.read_bytes(), session)
        with pytest.raises(ProjectError, match='不能接续'):
            await generate({'prompt': '接着上传的视频', 'referenceIds': [uploaded['id']], 'videoMode': 'continuation'})
        with pytest.raises(ProjectError, match='视频续写'):
            await generate({'prompt': '没有上一段', 'referenceIds': [], 'videoMode': 'continuation'})
        await manager.close()

    manager = None
    try:
        asyncio.run(run())
    finally:
        probe.close()


@pytest.mark.parametrize('size,error_code', [
    ((250, 450), 'reference_image_too_small'), ((256, 450), None), ((256, 800), 'reference_invalid'),
])
def test_fasth3_preflight_checks_imported_reference_image_geometry(project, size, error_code):
    store, value, session, canvas = project
    image = io.BytesIO()
    Image.new('RGB', size).save(image, format='PNG')
    asset = canvas.import_file(value['id'], str(uuid4()), 'portrait.png', image.getvalue(), session)
    manager = CreationGeneration(store, ModelConfigs(store.local.repository))
    adapter = VllmOmniGeneration(manager.store)
    config = {**H3, 'modelId': 'FastH3-Omni'}
    spec = dict(kind='video', prompt='Replace the assigned person.', promptContent=None,
                referenceIds=[asset['id']], videoMode='reference')
    if error_code is None:
        assert len(adapter.prepare_inputs(value['id'], spec, config)['references']) == 1
    else:
        with pytest.raises(ProjectError, match='256') as failure:
            adapter.prepare_inputs(value['id'], spec, config)
        assert failure.value.code == error_code


def test_other_models_keep_rejecting_video_references(project):
    store, value, _, _ = project
    seedance = {'kind': 'video', 'url': 'https://ark.cn-beijing.volces.com/api/plan/v3', 'modelId': 'doubao-seedance-2.0', 'apiKey': 'k'}
    with pytest.raises(ProjectError, match='不支持接续生成'):
        VolcengineGeneration(store).prepare_inputs(value['id'], {'kind': 'video', 'prompt': 'p', 'promptContent': None,
                                                                'referenceIds': [], 'videoMode': 'continuation'}, seedance)


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='media fixtures require ffmpeg')
@pytest.mark.parametrize('aspect_ratio,expected_size', [('9:16', '480x832'), ('21:9', '1120x480')])
def test_requested_length_and_canvas_reach_the_h3_request(project, tmp_path, aspect_ratio, expected_size):
    store, value, session, _ = project
    clip = tmp_path / 'clip.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=green:s=64x48:d=0.5', '-pix_fmt', 'yuv420p', str(clip)], check=True)
    server = FakeOmni(clip.read_bytes())
    configs = ModelConfigs(store.local.repository)
    config = configs.save('video', H3['url'], H3['modelId'], 'token', connection_type='self_hosted', protocol='vllm_omni', auth_mode='bearer')
    async def run():
        manager = CreationGeneration(store, configs)
        manager.provider = GenerationProviders(manager.store, httpx.MockTransport(server), poll_interval=0)
        task, pinned, private = prepare_command(manager, (store, value['id'], session), config, prompt='雨夜街头',
            parameters=dict(videoMode='first_frame', durationSeconds=10, aspectRatio=aspect_ratio, resolution='auto'))
        manager._launch(task, pinned, private)
        await asyncio.gather(*(job.future for job in manager.jobs.values()))
        done = tasks(manager, value['id'])[-1]
        assert done['status'] == 'succeeded', done['errorDetails']
        assert (done['parameters']['duration'], done['parameters']['ratio']) == (10, aspect_ratio)
        intent = store.snapshot(value['id']).generationSpecs[-1]
        assert intent.parameters.durationSeconds == 10 and intent.prompt == '雨夜街头'
        fields, _ = server.posts[0]
        assert fields['num_frames'] == '240'
        assert fields['size'] == expected_size
        assert json.loads(fields['extra_params']) == {'task': 't2va', 'aspect_ratio': aspect_ratio}
        await manager.close()
    asyncio.run(run())


def test_t2va_sends_aspect_ratio_with_and_without_size():
    sized_parameters = {'duration': 5, 'ratio': '16:9', 'resolution': '480p', 'size': '832x480'}
    fields, extra = generation_fields(sized_parameters, 'first_frame')
    assert fields['size'] == '832x480' and extra == {'task': 't2va', 'aspect_ratio': '16:9'}
    _, extra = generation_fields({}, 'first_frame')
    assert extra == {'task': 't2va', 'aspect_ratio': '16:9'}
    _, extra = generation_fields(sized_parameters, 'first_frame', has_images=True)
    assert extra == {'task': 'fl2va'}


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='media fixtures require ffmpeg')
def test_h3_guide_upload_preserves_reversed_source_frame_order(tmp_path):
    clip = tmp_path / 'raw.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=24',
                    '-frames:v', '24', '-pix_fmt', 'yuv420p', str(clip)], check=True)
    raw = clip.read_bytes()

    class Store:
        def asset(self, owner, asset_id):
            assert (owner, asset_id) == ('project', 'upstream')
            return raw, {'id': asset_id, 'name': 'raw.mp4', 'type': 'video/mp4'}

    task = {'projectId': 'project', 'videoMode': 'reference', 'parameters': {'duration': 5},
            'h3Guide': {'assetId': 'upstream', 'frames': (21, 0)}}
    adapter = VllmOmniGeneration(Store())
    inputs = {**prepared(), 'videos': [data_uri(raw, 'video/mp4')]}
    fields, files = adapter.form(H3, task, inputs)
    assert fields['quality'] == 'lossless'
    assert json.loads(fields['timeline_guides']) == [
        {'frame_index': 0, 'image': {'upload_index': 0}},
        {'frame_index': 21, 'image': {'upload_index': 1}},
    ]
    assert [(key, file[0]) for key, file in files] == [
        ('input_references', 'video_1.mp4'), ('guide_files', 'guide_0.png'), ('guide_files', 'guide_1.png')]
    for index, frame in enumerate((21, 0), 1):
        expected = tmp_path / f'expected-{frame}.png'
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(clip), '-vf', f'select=eq(n\\,{frame})',
                        '-frames:v', '1', str(expected)], check=True)
        assert files[index][1][1] == expected.read_bytes()
    task['h3Guide']['frames'] = (0, 24)
    with pytest.raises(ProjectError, match='导帧超出') as failure:
        adapter.form(H3, task, inputs)
    assert (failure.value.details.category, failure.value.details.stage) == ('reference', 'prepare')


def test_fasth3_guide_opt_in_is_scoped_to_a_model_deployment(project):
    store, _, _, _ = project
    configs = ModelConfigs(store.local.repository)
    fast = {**H3, 'modelId': 'FastH3-Omni'}
    legacy = input_rules(fast)['videoCapabilities']
    from opendirector.domain.providers.video_capabilities import VideoCapabilities

    assert VideoCapabilities.model_validate(legacy).model_dump(mode='json', exclude_none=True) == legacy
    assert 'timelineGuides' not in VideoCapabilities.model_validate({**legacy, 'timelineGuides': False}).model_dump()
    caps = {**legacy, 'timelineGuides': True}
    options = {'connection_type': 'self_hosted', 'protocol': 'vllm_omni'}
    saved = configs.save('video', fast['url'], fast['modelId'], 'token', video_capabilities=caps, **options)
    other = configs.save('video', 'http://other-gpu:8000/v1', fast['modelId'], 'token', **options)
    assert saved['inputRules']['videoCapabilities']['timelineGuides'] is True
    assert 'timelineGuides' not in other['inputRules']['videoCapabilities']
    retained = configs.save('video', fast['url'], fast['modelId'], 'new-token', saved['id'], **options)
    assert retained['videoCapabilities']['timelineGuides'] is True
    moved = configs.save('video', 'http://new-gpu:8000/v1', fast['modelId'], 'token', saved['id'], video_capabilities=caps, **options)
    assert 'timelineGuides' not in moved['inputRules']['videoCapabilities']
    with pytest.raises(ProjectError) as failure:
        configs.save_many('video', fast['url'], [fast['modelId'], 'FastH3-Omni-Other'], 'token', video_capabilities=caps, **options)
    assert failure.value.code == 'h3_timeline_guides_single_model'
    first, second = configs.save_many('video', fast['url'], [fast['modelId'], 'FastH3-Omni-Other'], 'token',
                                     model_options={fast['modelId']: {'videoCapabilities': caps}}, **options)
    assert first['inputRules']['videoCapabilities']['timelineGuides'] is True
    assert 'timelineGuides' not in second['inputRules']['videoCapabilities']


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='media fixtures require ffmpeg')
def test_fasth3_guided_job_uses_native_multipart_only_with_deployment_opt_in(tmp_path):
    clip = tmp_path / 'sample.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=24',
                    '-frames:v', '24', '-pix_fmt', 'yuv420p', str(clip)], check=True)
    raw = clip.read_bytes()

    class Store:
        def asset(self, owner, asset_id):
            assert owner == 'project' and asset_id in {'upstream', 'source'}
            return raw, {'id': asset_id, 'name': f'{asset_id} 768P 0.25-4.29', 'type': 'video/mp4',
                         'fingerprint': '', 'durationMs': 1000}

    server = FakeOmni(raw)
    providers = GenerationProviders(Store(), transport=httpx.MockTransport(server), poll_interval=0)
    fast = {**H3, 'modelId': 'FastH3-Omni'}
    config = {**fast, 'videoCapabilities': {**input_rules(fast)['videoCapabilities'], 'timelineGuides': True}}
    task = {'projectId': 'project', 'kind': 'video', 'videoMode': 'reference', 'referenceIds': ['source'],
            'prompt': 'Replace the subject.', 'parameters': {'duration': 5, 'num_frames': 124, 'seed': 812},
            'h3Guide': {'assetId': 'upstream', 'frames': (21, 0)}}
    accepted = []

    async def submitted(external_id):
        accepted.append(external_id)

    with pytest.raises(ProjectError) as failure:
        asyncio.run(providers.generate(fast, task, submitted))
    assert failure.value.code == 'h3_timeline_guides_unsupported'
    assert not server.posts
    anchor = {key: value for key, value in task.items() if key != 'h3Guide'}
    assert asyncio.run(providers.generate(fast, anchor, submitted)) == ('mp4', raw)
    anchor_fields, anchor_files = server.posts.pop()
    assert 'timeline_guides' not in anchor_fields
    assert anchor_files == [('input_references', 'video_1.mp4', 'video/mp4')]
    accepted.clear()
    assert asyncio.run(providers.generate(config, task, submitted)) == ('mp4', raw)
    assert accepted == ['video_gen_1']
    [(fields, files)] = server.posts
    assert {name: fields[name] for name in ('model', 'fps', 'num_frames', 'seed', 'size', 'guidance_scale',
                                            'num_inference_steps', 'quality')} == {
        'model': 'FastH3-Omni', 'fps': '24', 'num_frames': '124', 'seed': '812', 'size': '832x480',
        'guidance_scale': '1', 'num_inference_steps': '8', 'quality': 'lossless',
    }
    assert json.loads(fields['extra_params']) == {'task': 'ref2va', 'audio_flow_shift': 3}
    assert json.loads(fields['timeline_guides']) == [
        {'frame_index': 0, 'image': {'upload_index': 0}},
        {'frame_index': 21, 'image': {'upload_index': 1}},
    ]
    assert files == [('input_references', 'video_1.mp4', 'video/mp4'), ('guide_files', 'guide_0.png', 'image/png'),
                     ('guide_files', 'guide_1.png', 'image/png')]


def test_slow_h3_guide_extraction_keeps_peer_generation_and_cancel_responsive(monkeypatch):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    image = png()

    def extract(data, frames):
        assert data == b'guide-video' and frames == (21, 0)
        entered.set()
        release.wait(2)
        finished.set()
        return image, image

    class Store:
        def asset(self, owner, asset_id):
            assert (owner, asset_id) == ('project', 'upstream')
            return b'guide-video', {'id': asset_id, 'name': 'guide.mp4', 'type': 'video/mp4'}

    monkeypatch.setattr('opendirector.integrations.vllm_omni.extract_video_frames', extract)
    monkeypatch.setattr('opendirector.integrations.vllm_omni.generation_references', lambda *args: prepared())
    server = FakeOmni(b'result-video')
    adapter = VllmOmniGeneration(Store(), httpx.MockTransport(server), poll_interval=0)
    task = {'projectId': 'project', 'videoMode': 'reference', 'parameters': {'duration': 5},
            'h3Guide': {'assetId': 'upstream', 'frames': (21, 0)}}
    accepted = []

    async def submitted(external_id):
        accepted.append(external_id)

    async def run():
        pending = asyncio.create_task(adapter.generate(H3, task, submitted))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert not finished.is_set()
            peer = {key: value for key, value in task.items() if key != 'h3Guide'}
            assert await adapter.generate(H3, peer, submitted) == ('mp4', b'result-video')
            await adapter.cancel(H3, 'earlier-job')
            assert not pending.done()
            assert not finished.is_set()
            assert len(server.posts) == 1
        finally:
            release.set()
            await pending
        assert finished.is_set()
        assert len(server.posts) == len(accepted) == 2

    asyncio.run(run())


@pytest.mark.parametrize('guided', [False, True])
def test_h3_segments_require_a_source_before_dispatch_but_allow_incomplete_preview(monkeypatch, guided):
    loaded = []

    class Store:
        def asset(self, owner, asset_id):
            loaded.append(asset_id)
            return b'guide-video', {'id': asset_id, 'name': 'guide.mp4', 'type': 'video/mp4'}

    monkeypatch.setattr('opendirector.integrations.vllm_omni.extract_video_frames', lambda *args: (png(), png()))
    server = FakeOmni(b'result-video')
    providers = GenerationProviders(Store(), transport=httpx.MockTransport(server), poll_interval=0)
    fast = {**H3, 'modelId': 'FastH3-Omni'}
    config = {**fast, 'videoCapabilities': {**input_rules(fast)['videoCapabilities'], 'timelineGuides': True}}
    task = {'projectId': 'project', 'kind': 'video', 'videoMode': 'reference', 'referenceIds': [],
            'prompt': 'Replace the subject.', 'parameters': {'duration': 5}, 'h3Segment': True}
    if guided:
        task['h3Guide'] = {'assetId': 'upstream', 'frames': (0, 21)}
    assert providers.prepare_inputs('project', task, config, complete=False)['references'] == []
    accepted = []

    async def submitted(external_id):
        accepted.append(external_id)

    with pytest.raises(ProjectError) as failure:
        asyncio.run(providers.generate(config, task, submitted))
    assert failure.value.code == 'h3_timeline_guides_source_limit'
    assert not loaded and not server.posts and not accepted


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='media fixtures require ffmpeg')
def test_guide_only_submission_is_rejected_before_accepting_a_job(project):
    store, value, session, canvas = project
    fixture = Path(__file__).parents[3] / 'feature-assets/fasth3-segment-guide/fixture.mp4'
    asset = canvas.import_file(value['id'], str(uuid4()), 'guide.mp4', fixture.read_bytes(), session)
    configs = ModelConfigs(store.local.repository)
    fast = {**H3, 'modelId': 'FastH3-Omni'}
    config = configs.save('video', fast['url'], fast['modelId'], 'token',
        connection_type='self_hosted', protocol='vllm_omni', capability_auto_check=False,
        video_capabilities={**input_rules(fast)['videoCapabilities'], 'timelineGuides': True})
    request = generation_command((store, value['id'], session), config,
        parameters={'videoMode': 'reference', 'h3Segment': {}}, references=[asset['id']])
    snapshot = store.snapshot(value['id'])
    spec = next(item for item in snapshot.generationSpecs if item.id == request.payload.specId)
    reference = next(item for item in snapshot.references if item.targetSpecId == spec.id)
    updated = spec.model_copy(update={'parameters': spec.parameters.model_copy(update={
        'h3Segment': H3Segment(guideReferenceId=reference.id, sourceFrames=(0, 21))})})
    assert send(store, value['id'], 'generationSpec.update', session=session,
                versions=[ver('generation_spec', spec)], spec=updated).status == 'applied'
    snapshot = store.snapshot(value['id'])
    spec = next(item for item in snapshot.generationSpecs if item.id == spec.id)
    item = next(item for item in snapshot.canvasItems if item.id == request.payload.originItemId)
    request = parse_command(dict(commandId=uuid4(), projectId=value['id'], type='generation.submit',
        expectedVersions=[ver('generation_spec', spec), ver('canvas_item', item)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=item.id)))
    manager = CreationGeneration(store, configs)
    server = FakeOmni(b'result-video')
    manager.provider = GenerationProviders(manager.store, transport=httpx.MockTransport(server), poll_interval=0)
    receipt = manager.prepare(request, session=session)
    assert receipt.status == 'rejected'
    assert receipt.issues[0].code == 'h3_timeline_guides_source_limit'
    for language, message in [('zh-CN', 'H3 分段生成必须且只能引用一段源视频。'),
                              ('en-US', 'Use exactly one source video for an H3 segment.')]:
        assert localized_error_for_language(language, chinese=receipt.issues[0].message,
            status=422, code=receipt.issues[0].code) == message
    assert not store.snapshot(value['id']).jobs and not server.posts

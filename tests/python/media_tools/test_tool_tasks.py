import asyncio
import base64
import io
import json
import random
import subprocess
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from PIL import Image

from opendirector.agent.tools import AgentTools
from opendirector.application.media_tools.tool_task_lifecycle import ToolTaskWriteRejected
from opendirector.application.media_tools.tool_tasks import ToolTasks
from opendirector.domain.providers.capability_messages import MissingToolModelError
from opendirector.domain.providers.capabilities import TrackRequest
from opendirector.domain.projects import ProjectError
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from generation_helpers import new_project
from opendirector.infrastructure.local_projects import LocalProjects, child
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.model_adapters import OpenAIImages, adapter_for, capabilities_of
from opendirector.media import processing


pytestmark = pytest.mark.cpu

ZIMAGE = ('image', 'http://gpu:8210/v1', 'Tongyi-MAI/Z-Image-Turbo')
H3 = ('video', 'http://gpu:8010/v1', 'MiniMaxAI/MiniMax-H3')
TTS = ('audio', 'http://gpu:8220/v1', 'Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice')
CHAT = ('agent', 'http://gpu:8100/v1', 'Qwen/Qwen3-30B-A3B')
SAM3 = ('vision', 'http://gpu:8230/v1', 'facebook/sam3')
VDA = ('video', 'http://gpu:8250/v1', 'depth-anything/Video-Depth-Anything-Small')


def png(size=(64, 48), color='blue', mode='RGB'):
    out = io.BytesIO()
    Image.new(mode, size, color).save(out, 'PNG')
    return out.getvalue()


def mp4(seconds=1, size='64x36'):
    return subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc=size={size}:rate=24', '-t', str(seconds),
                           '-pix_fmt', 'yuv420p', '-f', 'mp4', '-movflags', 'frag_keyframe+empty_moov', 'pipe:1'],
                          capture_output=True, check=True).stdout


@pytest.fixture
def project(tmp_path):
    store, pid, session = new_project(tmp_path, '工具测试')
    return store, str(pid), session


def configure(store, *models):
    configs = ModelConfigs(store.local.repository)
    for kind, url, model in models:
        configs.save(kind, url, model, '', connection_type='self_hosted', protocol='vllm_omni' if kind in {'video', 'vision'} else 'openai')
    return configs


def upload(store, project_id, session, name, data):
    return CreationToolAssets(store).import_file(project_id, uuid4(), name, data, session)['id']


def images_server(calls, color='red'):
    def handle(request):
        assert request.url.path == '/v1/images/edits'
        body = request.read()
        calls.append(body)
        size = body.split(b'name="size"\r\n\r\n', 1)[1].split(b'\r\n', 1)[0].decode()
        width, height = map(int, size.split('x'))
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(png((width, height), color)).decode()}]})
    return handle


def run(store, configs, transport, project_id, session, value):
    async def go():
        tools = ToolTasks(store.local, configs, CreationToolAssets(store), transport=transport, poll_interval=0, projects=store)
        try:
            task = await tools.submit(project_id, {'id': str(uuid4()), 'boxes': [], 'parameters': {}, **value}, session)
            # Unexpected recipe exceptions must keep their original traceback.
            # Expected business failures are recorded by ToolTasks._run itself.
            await asyncio.gather(*tools.jobs.values())
            return tools.get(project_id, task['id'])
        finally:
            await tools.close()
    return asyncio.run(go())


def output_image(store, project_id, task, index=0):
    with store.local.transaction() as db:
        directory = store._find(db, project_id)[0]
    return Image.open(io.BytesIO(CreationToolAssets(store).read_bytes(project_id, task['outputs'][index]['id']))).convert('RGB')


def test_run_helper_surfaces_unexpected_background_recipe_exception(project, monkeypatch):
    from opendirector.application.media_tools import tool_image_edits
    store, project_id, session = project
    source = upload(store, project_id, session, 'poster.png', png((64, 36)))
    failure = RuntimeError('unexpected local media failure')
    def failed_scale(*args, **kwargs):
        raise failure
    monkeypatch.setattr(tool_image_edits.media, 'scale_to_long_edge', failed_scale)
    configs = ModelConfigs(store.local.repository)
    with pytest.raises(RuntimeError, match='unexpected local media failure') as caught:
        run(store, configs, None, project_id, session,
            {'tool': 'image-hd', 'sourceAssetIds': [source], 'parameters': {'resolution': '2K'}})
    assert caught.value is failure
    tasks = ToolTasks(store.local, configs, None, projects=store).list(project_id)
    assert len(tasks) == 1 and tasks[0]['status'] == 'failed' and tasks[0]['outputs'] == []


def test_adapters_declare_capabilities_from_profiles_not_operations():
    def config(kind, url, model, protocol='openai'):
        return {'kind': kind, 'url': url, 'modelId': model, 'protocol': protocol, 'connectionType': 'self_hosted'}
    assert capabilities_of(config(*ZIMAGE)) == {'image.generate', 'image.edit'}
    assert capabilities_of(config(*H3, protocol='vllm_omni')) == {'video.generate', 'video.first_frame', 'video.edit'}
    assert capabilities_of(config(*TTS)) == {'audio.speech'}
    # Music models share /audio/speech with TTS; the protocol, not the model name, selects the role.
    assert capabilities_of(config('audio', 'http://gpu:8240/v1', 'm-a-p/YuE2-3B', 'vllm_omni_music')) == {'audio.music'}
    assert capabilities_of(config('audio', 'http://gpu:8260/v1', 'm-a-p/SheetSage2', 'vllm_omni_score')) == {'audio.score'}
    assert capabilities_of(config(*CHAT)) == {'text.chat'}
    assert capabilities_of(config(*SAM3, protocol='vllm_omni')) == {'image.segment', 'video.matting'}
    assert capabilities_of(config(*VDA, protocol='vllm_omni_depth')) == {'video.motion_capture'}
    assert capabilities_of(config('video', 'https://ark.cn-beijing.volces.com/api/plan/v3', 'doubao-seedance-2.0', None)) == set()
    # vLLM-Omni renders free sizes on the 16-pixel latent grid; OpenAI picks its nearest fixed size.
    assert adapter_for(config(*ZIMAGE)).size(4000, 2000) == (1536, 768)
    assert OpenAIImages().size(1600, 900) == (1536, 1024)


def test_catalog_reports_availability_by_capability(project):
    store, _, _ = project
    empty = ToolTasks(store.local, ModelConfigs(store.local.repository), None, projects=store).catalog()
    tools = {item['id']: item for item in empty['tools']}
    assert not tools['outpaint']['available'] and '图生图' in tools['outpaint']['reason']
    assert tools['audio-separation']['available'] and not tools['video-edit']['available']
    # Local recipes need no model at all.
    assert tools['image-hd']['available'] and tools['video-upscale']['available']
    configured = ToolTasks(store.local, configure(store, ZIMAGE, H3, TTS, CHAT), None, projects=store).catalog()
    tools = {item['id']: item for item in configured['tools']}
    assert tools['outpaint']['available'] and tools['dynamic-poster']['available'] and tools['video-subtitle-erasure']['available']
    assert tools['outpaint']['models']['image.edit'][0]['label'] == 'Z-Image-Turbo'
    assert tools['cutout']['available']  # A confirmed/manual mask is applied locally.
    assert not configured['selectionPreview']['available']
    assert not tools['layer-decompose']['available'] and '图像分割' in tools['layer-decompose']['reason']
    assert {'image.edit', 'video.first_frame', 'audio.speech', 'text.chat'} <= set(configured['capabilities'])
    assert any(field['key'] == 'preset' and field['options'] for field in tools['image-presets']['fields'])
    preset_field = next(field for field in tools['image-presets']['fields'] if field['key'] == 'preset')
    assert [option['label'] for option in preset_field['options']] == ['人物三视图', '人物四视图', '面部三视图', '产品三视图', '连续分镜图', '多机位']
    emphasis = next(field for field in tools['image-presets']['fields'] if field['key'] == 'faceEmphasis')
    assert emphasis['type'] == 'boolean' and emphasis['required'] is False


def test_outpaint_keeps_original_pixels_and_returns_requested_size(project):
    store, project_id, session = project
    configs = configure(store, ZIMAGE)
    source = upload(store, project_id, session, 'blue.png', png((64, 48), 'blue'))
    calls = []
    task = run(store, configs, httpx.MockTransport(images_server(calls)), project_id, session,
               {'tool': 'outpaint', 'sourceAssetIds': [source],
                'parameters': {'left': 0.5, 'right': 0.5, 'top': 0, 'bottom': 0, 'outputWidth': 128, 'outputHeight': 48, 'prompt': '海边'}})
    assert task['status'] == 'succeeded', task['error']
    assert b'name="strength"' in calls[0] and '海边'.encode() in calls[0]
    # Edits keep the service defaults: strength picks where on the step schedule the edit starts.
    assert b'name="num_inference_steps"' not in calls[0] and b'name="guidance_scale"' not in calls[0]
    image = output_image(store, project_id, task)
    assert image.size == (128, 48)
    assert image.getpixel((64, 24))[2] > 200 and image.getpixel((2, 24))[0] > 200  # original centre, drawn border


def test_outpaint_asks_instruction_editors_to_pull_the_camera_back(project):
    # Qwen-Image ignores strength and recomposes a padded canvas, so it gets the original and a zoom-out instruction.
    store, project_id, session = project
    configs = configure(store, ('image', 'http://gpu:8210/v1', 'Qwen/Qwen-Image-2.1'))
    source = upload(store, project_id, session, 'blue.png', png((64, 48), 'blue'))
    calls = []
    task = run(store, configs, httpx.MockTransport(images_server(calls)), project_id, session,
               {'tool': 'outpaint', 'sourceAssetIds': [source], 'parameters': {'left': 0, 'right': 1, 'top': 0, 'bottom': 0}})
    assert task['status'] == 'succeeded', task['error']
    body = calls[0]
    assert '镜头拉远'.encode() in body and '位于新画面的左侧'.encode() in body and '在右侧新增'.encode() in body
    assert b'name="strength"' not in body
    assert Image.open(io.BytesIO(body[body.index(b'\x89PNG'):])).size == (64, 48)  # the original, not a padded canvas
    assert output_image(store, project_id, task).size == (128, 48)


@pytest.mark.parametrize('model', ['doubao-seedream-5.0-pro', 'doubao-seedream-4-5-251128', 'ep-test-image'])
def test_outpaint_uses_ark_image_generation_with_configured_model(project, model):
    store, project_id, session = project
    configs = ModelConfigs(store.local.repository)
    configs.save('image', 'https://ark.cn-beijing.volces.com/api/plan/v3', model, 'test-key', protocol='volcengine')
    source = upload(store, project_id, session, 'blue.png', png())
    calls = []

    def handle(request):
        assert request.method == 'POST'
        assert request.url.path == '/api/plan/v3/images/generations'
        body = json.loads(request.read())
        calls.append(body)
        width, height = map(int, body['size'].split('x'))
        assert 3686400 <= width * height <= 4624220
        assert abs(width / height - 128 / 48) < 0.01
        assert 'output_format' not in body
        jpeg = io.BytesIO()
        Image.new('RGB', (64, 48), 'blue').save(jpeg, 'JPEG')
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(jpeg.getvalue()).decode()}]})

    tools = ToolTasks(store.local, configs, None, projects=store).catalog()['tools']
    outpaint = next(item for item in tools if item['id'] == 'outpaint')
    assert outpaint['available'] and outpaint['models']['image.edit'][0]['label'] == model
    task = run(store, configs, httpx.MockTransport(handle), project_id, session,
               {'tool': 'outpaint', 'sourceAssetIds': [source], 'parameters': {'right': 1, 'prompt': '延伸地板'}})
    assert task['status'] == 'succeeded', task['error']
    body, = calls
    assert body['model'] == model and '延伸地板' in body['prompt'] and '在右侧新增' in body['prompt']
    assert body['image'].startswith('data:image/png;base64,')
    assert Image.open(io.BytesIO(base64.b64decode(body['image'].split(',', 1)[1]))).size == (64, 48)
    assert output_image(store, project_id, task).size == (128, 48)


def test_inpainting_only_changes_the_masked_region(project):
    store, project_id, session = project
    configs = configure(store, ZIMAGE)
    source = upload(store, project_id, session, 'blue.png', png((64, 64), 'blue'))
    mask = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    mask.paste((255, 255, 255, 255), (40, 40, 64, 64))
    out = io.BytesIO()
    mask.save(out, 'PNG')
    mask_id = upload(store, project_id, session, 'mask.png', out.getvalue())
    task = run(store, configs, httpx.MockTransport(images_server([])), project_id, session,
               {'tool': 'inpainting-remove', 'sourceAssetIds': [source], 'maskAssetId': mask_id})
    assert task['status'] == 'succeeded', task['error']
    image = output_image(store, project_id, task)
    assert image.getpixel((5, 5)) == (0, 0, 255) and image.getpixel((60, 60))[0] > 200


@pytest.mark.parametrize('cdn_result', ['image', 'timeout', 'invalid_url', 'malformed_url'])
def test_smart_edit_accepts_cdn_results_without_forwarding_the_service_key(project, cdn_result, public_cdn):
    store, project_id, session = project
    configs = ModelConfigs(store.local.repository)
    configs.save('image', 'https://images.test/v1', 'seedream-5.0-pro', 'service-secret', protocol='openai')
    source = upload(store, project_id, session, 'blue.png', png())
    mask = upload(store, project_id, session, 'mask.png', base64.b64decode(box_mask((64, 48), (10, 8, 30, 32))))
    calls = []

    def handle(request):
        calls.append(request.method)
        if request.method == 'POST':
            assert request.headers['authorization'] == 'Bearer service-secret'
            assert b'b64_json' in request.read()
            url = 'file:///private.png' if cdn_result == 'invalid_url' else 'https://cdn.test/result.png'
            if cdn_result == 'malformed_url':
                url = 'https://[broken/result.png'
            return httpx.Response(200, json={'data': [{'url': url}]})
        assert request.url.host == '93.184.216.34' and request.headers['host'] == 'cdn.test'
        assert 'authorization' not in request.headers
        if cdn_result == 'timeout':
            raise httpx.ReadTimeout('download interrupted', request=request)
        return httpx.Response(200, content=png(color='red'))

    task = run(store, configs, httpx.MockTransport(handle), project_id, session,
               {'tool': 'smart-edit', 'sourceAssetIds': [source], 'maskAssetId': mask,
                'parameters': {'editMode': 'selection', 'prompt': '改成红色'}})
    assert calls.count('POST') == 1
    if cdn_result == 'image':
        assert task['status'] == 'succeeded', task['error']
        result = output_image(store, project_id, task)
        assert result.getpixel((20, 20)) == (255, 0, 0)
        assert result.getpixel((5, 5)) == (0, 0, 255)
    else:
        assert task['status'] == 'failed'
        assert '提交结果不明' not in task['error']
        assert ('连接超时' if cdn_result == 'timeout' else '接口协议') in task['error']
        if cdn_result in {'invalid_url', 'malformed_url'}:
            assert calls == ['POST']


def test_presets_return_one_output_per_shot_and_local_hd_needs_no_model(project):
    store, project_id, session = project
    configs = configure(store, ZIMAGE)
    source = upload(store, project_id, session, 'blue.png', png())
    calls = []
    task = run(store, configs, httpx.MockTransport(images_server(calls)), project_id, session,
               {'tool': 'image-presets', 'sourceAssetIds': [source], 'parameters': {'preset': 'storyboard'}})
    assert task['status'] == 'succeeded' and len(task['outputs']) == 4 and len(calls) == 4
    task = run(store, configs, None, project_id, session,
               {'tool': 'image-hd', 'sourceAssetIds': [source], 'parameters': {'kind': 'normal', 'resolution': '2K'}})
    assert task['status'] == 'succeeded' and output_image(store, project_id, task).size == (2048, 1536)


@pytest.mark.parametrize('preset,count,size', [
    ('three-view', 1, (2048, 1152)),
    ('four-view', 1, (3456, 1152)),
    ('face-three-view', 1, (3456, 1152)),
    ('product-three-view', 1, (2048, 1152)),
    ('storyboard', 4, (2048, 1152)),
    ('multi-camera', 4, (2048, 1152)),
])
def test_image_presets_reframe_portrait_reference_and_register_each_result(project, preset, count, size):
    store, project_id, session = project
    configs = configure(store, ZIMAGE)
    original = png((64, 96))
    source = upload(store, project_id, session, 'portrait.png', original)
    calls = []
    task = run(store, configs, httpx.MockTransport(images_server(calls)), project_id, session,
               {'tool': 'image-presets', 'sourceAssetIds': [source], 'parameters': {'preset': preset}})
    assert task['status'] == 'succeeded', task.get('error')
    assert len(calls) == len(task['outputs']) == count
    assert all(output_image(store, project_id, task, index).size == size for index in range(count))
    assert CreationToolAssets(store).read_bytes(project_id, source) == original
    for body in calls:
        rendered_size = body.split(b'name="size"\r\n\r\n', 1)[1].split(b'\r\n', 1)[0].decode()
        width, height = map(int, rendered_size.split('x'))
        assert width / height == pytest.approx(size[0] / size[1], abs=.04)
    if preset == 'face-three-view':
        assert '左侧90度'.encode() in calls[0] and '右侧90度'.encode() in calls[0]
        # The three heads must stay apart; touching profiles are the reported defect.
        assert '不接触、不重叠、不粘连'.encode() in calls[0]
        # The last two heads must face opposite ways; two matching profiles were the second defect.
        assert '鼻尖朝向画面右方'.encode() in calls[0] and '鼻尖朝向画面左方'.encode() in calls[0]
        assert '朝向相反、左右镜像对称'.encode() in calls[0]
    elif preset == 'product-three-view':
        assert '近正交投影'.encode() in calls[0]
    elif preset == 'four-view':
        assert '正面全身、右侧90度全身、背面全身、正脸特写'.encode() in calls[0]
        assert '下巴以上完全在画框外'.encode() not in calls[0]


@pytest.mark.parametrize('preset,crops_front_and_side', [('four-view', True), ('three-view', False)])
def test_face_emphasis_only_affects_the_four_view_preset(project, preset, crops_front_and_side):
    store, project_id, session = project
    configs = configure(store, ZIMAGE)
    source = upload(store, project_id, session, 'portrait.png', png((64, 96)))
    calls = []
    task = run(store, configs, httpx.MockTransport(images_server(calls)), project_id, session,
               {'tool': 'image-presets', 'sourceAssetIds': [source],
                'parameters': {'preset': preset, 'faceEmphasis': True}})
    assert task['status'] == 'succeeded', task.get('error')
    assert len(task['outputs']) == len(calls) == 1
    assert ('眼睛、鼻子和嘴留在画外'.encode() in calls[0]) == crops_front_and_side
    if crops_front_and_side:
        assert '第3格：从头顶到鞋底的背面全身'.encode() in calls[0]
        assert '第4格：唯一可见五官的正脸头肩特写'.encode() in calls[0]
        assert '保持上传参考图的原始成像方式与画风'.encode() in calls[0]


def test_submission_rejects_tools_without_a_capable_model(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'blue.png', png())
    tools = ToolTasks(store.local, configure(store, TTS), CreationToolAssets(store), projects=store)
    for tool, capability, message in (
        ('outpaint', 'image.edit', '没有可用的「图生图/图片编辑」模型'),
        ('layer-decompose', 'image.segment', '图像分割'),
    ):
        with pytest.raises(ToolTaskWriteRejected, match=message) as rejected:
            asyncio.run(tools.submit(project_id, {'id': str(uuid4()), 'tool': tool, 'sourceAssetIds': [source], 'parameters': {}}, session))
        assert isinstance(rejected.value, MissingToolModelError)
        assert rejected.value.capability == capability
    with pytest.raises(ProjectError, match='类型与工具不匹配'):
        asyncio.run(ToolTasks(store.local, configure(store, ZIMAGE), CreationToolAssets(store), projects=store).submit(
            project_id, {'id': str(uuid4()), 'tool': 'video-upscale', 'sourceAssetIds': [source], 'parameters': {}}, session))


def video_server(log, *, hold=False):
    clip = mp4(1)

    def handle(request):
        log.append((request.method, request.url.path))
        if request.method == 'POST':
            body = request.read()
            assert b'fl2va' in body and b'name="input_reference"' in body
            return httpx.Response(200, json={'id': 'video_1', 'status': 'queued'})
        if request.method == 'DELETE':
            return httpx.Response(200, json={'id': 'video_1', 'status': 'cancelled'})
        if request.url.path.endswith('/content'):
            return httpx.Response(200, content=clip, headers={'content-type': 'video/mp4'})
        return httpx.Response(200, json={'id': 'video_1', 'status': 'in_progress' if hold else 'completed'})
    return handle


def test_dynamic_poster_runs_first_frame_video_and_cancel_reaches_the_service(project):
    store, project_id, session = project
    configs = configure(store, H3)
    source = upload(store, project_id, session, 'poster.png', png((64, 36)))
    log = []
    task = run(store, configs, httpx.MockTransport(video_server(log)), project_id, session,
               {'tool': 'dynamic-poster', 'sourceAssetIds': [source], 'parameters': {'prompt': '霓虹闪烁'}})
    assert task['status'] == 'succeeded', task['error']
    assert task['outputs'][0]['kind'] == 'video' and ('GET', '/v1/videos/video_1/content') in log

    async def cancel():
        log.clear()
        tools = ToolTasks(store.local, configs, CreationToolAssets(store), transport=httpx.MockTransport(video_server(log, hold=True)), poll_interval=0.01, projects=store)
        task = await tools.submit(project_id, {'id': str(uuid4()), 'tool': 'dynamic-poster', 'sourceAssetIds': [source], 'parameters': {}}, session)
        while not any(method == 'GET' for method, _ in log):
            await asyncio.sleep(0.01)
        return await tools.cancel(project_id, task['id'], session)
    cancelled = asyncio.run(cancel())
    assert cancelled['status'] == 'cancelled' and ('DELETE', '/v1/videos/video_1') in log


def sound_mp4(seconds, *, channels=2, size='64x36'):
    return subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc=size={size}:rate=24', '-f', 'lavfi', '-i',
                           f'sine=frequency=440:sample_rate=48000', '-t', str(seconds), '-ac', str(channels), '-pix_fmt', 'yuv420p',
                           '-c:a', 'aac', '-f', 'mp4', '-movflags', 'frag_keyframe+empty_moov', 'pipe:1'],
                          capture_output=True, check=True).stdout


def edit_server(bodies):
    clips = {}

    def handle(request):
        if request.method == 'POST':
            body = request.read()
            bodies.append(body)
            # Like H3, return the requested frame count at 24 fps.
            clips[f'edit_{len(bodies)}'] = sound_mp4(int(mask_part(body, 'num_frames')) / 24)
            assert b'name="source_video"' in body and b'name="video_noise_mask"' in body and b'name="audio_noise_mask"' in body
            return httpx.Response(200, json={'id': f'edit_{len(bodies)}', 'status': 'queued'})
        if request.url.path.endswith('/content'):
            return httpx.Response(200, content=clips[request.url.path.split('/')[-2]], headers={'content-type': 'video/mp4'})
        return httpx.Response(200, json={'id': 'edit', 'status': 'completed'})
    return handle


def mask_part_raw(body, name):
    return body.split(f'name="{name}"'.encode(), 1)[1].split(b'\r\n\r\n', 1)[1].split(b'\r\n--', 1)[0]


def mask_part(body, name):
    return json.loads(body.split(f'name="{name}"'.encode(), 1)[1].split(b'\r\n\r\n', 1)[1].split(b'\r\n--', 1)[0])


def test_h3_edit_masks_follow_its_frame_and_audio_grids():
    from opendirector.domain.providers.capabilities import EditMask
    from opendirector.integrations.model_adapters import VllmOmniVideo
    frames = VllmOmniVideo.frames(5)
    assert frames == 124 and VllmOmniVideo.canvas(1920, 1080) == (1344, 736)
    picture = VllmOmniVideo.picture_mask(EditMask(1.0, None, 2, 3), frames)
    assert len(picture) == frames and picture[47] == [[0.0]] and picture[48] == [[1.0]] and picture[72] == [[0.0]]
    sound = VllmOmniVideo.sound_mask(EditMask(1.0, None, 2, 3), frames)
    assert len(sound) == round(frames * 5 / 3) and sound[0] == 0.0 and sum(sound) > 0
    assert VllmOmniVideo.picture_mask(None, frames) == 0.0 and VllmOmniVideo.picture_mask(EditMask(0.7), frames) == 0.7


@pytest.mark.merge
def test_partial_reshoot_redraws_only_its_window(project):
    store, project_id, session = project
    configs = configure(store, H3)
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(6))
    bodies = []
    task = run(store, configs, httpx.MockTransport(edit_server(bodies)), project_id, session,
               {'tool': 'video-partial-reshoot', 'sourceAssetIds': [source],
                'parameters': {'prompt': '换成雨夜', 'startMs': 2000, 'endMs': 3000}})
    assert task['status'] == 'succeeded', task['error']
    assert len(bodies) == 1 and abs(task['outputs'][0]['durationMs'] - 6000) < 300
    picture, sound = mask_part(bodies[0], 'video_noise_mask'), mask_part(bodies[0], 'audio_noise_mask')
    assert picture[0] == [[0.0]] and any(frame == [[1.0]] for frame in picture) and 0 < sum(sound) < len(sound)


@pytest.mark.merge
def test_long_video_edit_runs_piecewise_and_subtitles_default_to_the_bottom_band(project):
    store, project_id, session = project
    configs = configure(store, H3)
    source = upload(store, project_id, session, 'long.mp4', sound_mp4(20))
    bodies = []
    task = run(store, configs, httpx.MockTransport(edit_server(bodies)), project_id, session,
               {'tool': 'video-edit', 'sourceAssetIds': [source], 'parameters': {'prompt': '把垃圾桶换成花坛'}})
    assert task['status'] == 'failed' and '框选' in task['error']
    task = run(store, configs, httpx.MockTransport(edit_server(bodies)), project_id, session,
               {'tool': 'video-edit', 'sourceAssetIds': [source], 'parameters': {'prompt': '把垃圾桶换成花坛'},
                'boxes': [{'x': 32, 'y': 0, 'width': 32, 'height': 36}]})
    assert task['status'] == 'succeeded', task['error']
    region = mask_part(bodies[0], 'video_noise_mask')
    assert len(bodies) == 2 and region[0][0] == 0.0 and region[0][-1] == 1.0 and mask_part(bodies[0], 'audio_noise_mask') == 0.0
    assert len(task['videoExecution']['requests']) == len(task['videoExecution']['pieces']) == 2
    for body, checked in zip(bodies, task['videoExecution']['requests'], strict=True):
        assert mask_part(body, 'fps') == checked['fps']
        assert mask_part(body, 'num_frames') == checked['num_frames']
        assert mask_part_raw(body, 'size').decode() == checked['size']
        assert mask_part(body, 'extra_params')['task'] == checked['task']
    assert abs(task['outputs'][0]['durationMs'] - 20000) < 500
    bodies.clear()
    clip = upload(store, project_id, session, 'clip.mp4', sound_mp4(5))
    task = run(store, configs, httpx.MockTransport(edit_server(bodies)), project_id, session,
               {'tool': 'video-subtitle-erasure', 'sourceAssetIds': [clip], 'parameters': {'confirmed': True}})
    band = mask_part(bodies[0], 'video_noise_mask')
    assert task['status'] == 'succeeded' and band[0] == [0.0] and band[-1] == [1.0]
    assert b'name="negative_prompt"' in bodies[0] and b'continues the surrounding scene' in bodies[0]
    assert b'subtitles' not in mask_part_raw(bodies[0], 'prompt')


def test_video_prompts_are_translated_only_when_a_chat_model_is_connected():
    from opendirector.application.media_tools.tool_operations import ToolContext

    async def chat(request):
        return 'The girl turns toward the sea'

    def context(chat_model):
        return ToolContext(sources=[], mask=None, boxes=[], parameters={}, image_model=None, video_model=None,
                           progress=None, chat_model=chat_model)
    assert asyncio.run(context(chat).video_prompt('女孩转身望向大海', 'Keep it.')) == 'The girl turns toward the sea. Keep it.'
    assert asyncio.run(context(None).video_prompt('女孩转身望向大海', 'Keep it.')) == '女孩转身望向大海. Keep it.'
    assert asyncio.run(context(chat).video_prompt('', 'Keep it.')) == 'Keep it.'


def test_audio_separation_is_local(project):
    store, project_id, session = project
    configs = configure(store)
    clip = upload(store, project_id, session, 'clip.mp4', sound_mp4(2))
    task = run(store, configs, None, project_id, session,
               {'tool': 'audio-separation', 'sourceAssetIds': [clip], 'parameters': {'mode': 'all'}})
    assert task['status'] == 'succeeded', task['error']
    assert [item['kind'] for item in task['outputs']] == ['audio', 'video']
    task = run(store, configs, None, project_id, session,
               {'tool': 'audio-separation', 'sourceAssetIds': [clip], 'parameters': {'mode': 'voice'}})
    assert task['status'] == 'succeeded' and task['outputs'][0]['kind'] == 'audio'
    mono = upload(store, project_id, session, 'mono.mp4', sound_mp4(2, channels=1))
    task = run(store, configs, None, project_id, session,
               {'tool': 'audio-separation', 'sourceAssetIds': [mono], 'parameters': {'mode': 'backgroundSound'}})
    assert task['status'] == 'failed' and '单声道' in task['error']
    with pytest.raises(ProjectError, match='音轨分离'):
        asyncio.run(ToolTasks(store.local, configs, CreationToolAssets(store), projects=store).submit(
            project_id, {'id': str(uuid4()), 'tool': 'audio-separation', 'sourceAssetIds': [clip], 'parameters': {'mode': 'soundEffects'}}, session))


def test_interrupted_tasks_are_reported_after_restart(project):
    store, project_id, session = project
    tools = ToolTasks(store.local, configure(store), CreationToolAssets(store), projects=store)
    with store.local.transaction() as db:
        directory = store._find(db, project_id)[0]
    task_id = str(uuid4())
    folder = child(directory, 'tool-tasks')
    folder.mkdir(exist_ok=True)
    (folder / f'{task_id}.json').write_text(json.dumps({'id': task_id, 'status': 'running', 'tool': 'outpaint'}))
    assert tools.get(project_id, task_id)['status'] == 'running'
    asyncio.run(tools.recover())
    assert tools.get(project_id, task_id)['status'] == 'interrupted'


def test_qwen_image_edits_with_condition_images_on_its_grid_without_strength():
    from opendirector.domain.providers.capabilities import ImageRequest
    from opendirector.domain.input_rules import input_rules
    config = {'kind': 'image', 'url': 'http://gpu:8210/v1', 'modelId': 'Qwen/Qwen-Image-2.1', 'protocol': 'openai', 'connectionType': 'self_hosted'}
    rules = input_rules(config)
    assert rules['profile'] == 'vllm-omni-qwen-image' and rules['maxImages'] == 4 and 'image' in rules['allowedKinds']
    adapter = adapter_for(config)
    assert adapter.capabilities == {'image.generate', 'image.edit', 'image.cutout'} and adapter.size(1366, 768) == (1376, 768)
    calls = []
    adapter.transport = httpx.MockTransport(images_server(calls))
    result = asyncio.run(adapter.image(config, ImageRequest(prompt='换成黄色雨衣', width=1000, height=600, image=png(), strength=0.7,
                                                            references=(png(color='red'),) * 3)))
    body = calls[0]
    assert result.suffix == 'png' and body.count(b'name="image"') == 4 and b'name="strength"' not in body
    assert b'name="size"\r\n\r\n992x608' in body


def test_cutout_keeps_original_pixels_with_the_model_matte(project):
    store, project_id, session = project
    configs = ModelConfigs(store.local.repository)
    configs.save('image', 'http://gpu:8210/v1', 'Qwen/Qwen-Image-2.1', '', connection_type='self_hosted', protocol='openai')
    source = upload(store, project_id, session, 'blue.png', png((64, 48), 'blue'))
    bodies = []

    def matte(request):
        bodies.append(request.read())
        layer = Image.new('RGBA', (64, 48), (0, 0, 0, 0))
        layer.paste((200, 200, 200, 255), (16, 8, 48, 40))
        out = io.BytesIO()
        layer.save(out, 'PNG')
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(out.getvalue()).decode()}]})
    task = run(store, configs, httpx.MockTransport(matte), project_id, session, {'tool': 'cutout', 'sourceAssetIds': [source]})
    assert task['status'] == 'succeeded', task['error']
    assert b'name="background"' in bodies[0] and b'RGBA' in bodies[0]
    with store.local.transaction() as db:
        directory = store._find(db, project_id)[0]
    image = Image.open(io.BytesIO(CreationToolAssets(store).read_bytes(project_id, task['outputs'][0]['id'])))
    assert image.mode == 'RGBA' and image.getpixel((32, 24)) == (0, 0, 255, 255) and image.getpixel((2, 2))[3] == 0


def box_mask(size, box):
    mask = Image.new('L', size, 0)
    mask.paste(255, box)
    out = io.BytesIO()
    mask.save(out, 'PNG')
    return base64.b64encode(out.getvalue()).decode()


def segmentation_server(log, answers, *, edits=None):
    """SAM 3 image endpoint answering per prompt (or per box when the prompt is empty), plus optional image edits."""
    def handle(request):
        body = request.read()
        if request.url.path == '/v1/images/edits' and edits is not None:
            return images_server(edits)(httpx.Request('POST', request.url, content=body, headers=request.headers))
        assert request.url.path == '/v1/images/segmentations'
        field = lambda name: body.split(f'name="{name}"\r\n\r\n'.encode(), 1)[1].split(b'\r\n', 1)[0].decode() if f'name="{name}"'.encode() in body else ''
        key = field('prompt') or field('boxes')
        log.append(key)
        return httpx.Response(200, json={'width': 64, 'height': 48, 'mask_format': 'png', 'data': [
            {'score': score, 'box': list(box), 'mask': box_mask((64, 48), box)} for score, box in answers.get(key, [])]})
    return handle


def output_rgba(store, project_id, task, index=0):
    with store.local.transaction() as db:
        directory = store._find(db, project_id)[0]
    return Image.open(io.BytesIO(CreationToolAssets(store).read_bytes(project_id, task['outputs'][index]['id']))).convert('RGBA')


def test_vision_models_default_to_the_vllm_omni_protocol(project):
    store, _, _ = project
    saved = ModelConfigs(store.local.repository).save('vision', 'http://gpu:8230/v1', 'facebook/sam3', '', connection_type='self_hosted')
    assert saved['protocol'] == 'vllm_omni' and saved['inputRules']['profile'] == 'vllm-omni-segmentation'
    with pytest.raises(ProjectError, match='不兼容'):
        ModelConfigs(store.local.repository).save('vision', 'http://gpu:8230/v1', 'facebook/sam3', '', connection_type='self_hosted', protocol='openai')


def test_layer_decompose_splits_distinct_objects_and_fills_the_background(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'blue.png', png())
    log, edits = [], []
    # "person" and "animal" find the same region; it becomes one layer.
    answers = {'person': [(0.9, (0, 0, 32, 48))], 'animal': [(0.6, (0, 0, 32, 48))], 'vehicle': [(0.8, (40, 10, 60, 30))]}
    transport = httpx.MockTransport(segmentation_server(log, answers, edits=edits))
    task = run(store, configure(store, SAM3, ZIMAGE), transport, project_id, session,
               {'tool': 'layer-decompose', 'sourceAssetIds': [source], 'parameters': {'mode': 'smart'}})
    assert task['status'] == 'succeeded', task['error']
    assert [item['title'] for item in task['outputs']] == ['背景', '图层 1 · 人物', '图层 2 · 交通工具']
    assert log[:3] == ['person', 'animal', 'vehicle'] and len(edits) == 1
    background, person, vehicle = (output_rgba(store, project_id, task, index) for index in range(3))
    # The background is redrawn (red) under the layers and keeps the source elsewhere.
    assert background.getpixel((10, 20))[:3] == (255, 0, 0) and background.getpixel((46, 44))[:3] == (0, 0, 255)
    assert person.getpixel((10, 20)) == (0, 0, 255, 255) and person.getpixel((50, 20))[3] == 0
    assert vehicle.getpixel((50, 20))[3] == 255 and vehicle.getpixel((10, 20))[3] == 0


def test_layer_decompose_by_boxes_and_description_without_an_editor(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'blue.png', png())
    log = []
    # An exemplar box returns every similar object; only the enclosed one is kept.
    answers = {'[[40.0, 10.0, 60.0, 30.0]]': [(0.9, (0, 0, 20, 20)), (0.8, (41, 11, 59, 29))],
               'person': [(0.9, (0, 0, 32, 48))], 'dog': []}
    transport = httpx.MockTransport(segmentation_server(log, answers))
    configs = configure(store, SAM3)
    task = run(store, configs, transport, project_id, session,
               {'tool': 'layer-decompose', 'sourceAssetIds': [source], 'parameters': {'mode': 'boxes'},
                'boxes': [{'x': 40, 'y': 10, 'width': 20, 'height': 20}]})
    assert task['status'] == 'succeeded', task['error']
    assert [item['title'] for item in task['outputs']] == ['背景（未补全）', '图层 1 · 对象 1']
    layer = output_rgba(store, project_id, task, 1)
    assert layer.getpixel((50, 20))[3] == 255 and layer.getpixel((5, 5))[3] == 0
    assert output_rgba(store, project_id, task, 0).getpixel((50, 20))[3] == 0
    # Common Chinese subjects map to concepts without a chat model; other words need one.
    task = run(store, configs, transport, project_id, session,
               {'tool': 'layer-decompose', 'sourceAssetIds': [source], 'parameters': {'mode': 'description', 'prompt': '人物，狗'}})
    assert task['status'] == 'succeeded' and log[-2:] == ['person', 'dog']
    task = run(store, configs, transport, project_id, session,
               {'tool': 'layer-decompose', 'sourceAssetIds': [source], 'parameters': {'mode': 'description', 'prompt': '吉他'}})
    assert task['status'] == 'failed' and '吉他' in task['error']
    assert task['errorDetails'] == {'code': 'tool_concept_translation', 'params': {'label': '吉他'}}


def test_selection_preview_returns_alpha_masks_without_output_assets(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'blue.png', png())
    log = []
    answers = {'person': [(0.9, (0, 0, 32, 48))], 'animal': [(0.6, (0, 0, 32, 48))],
               'vehicle': [(0.8, (40, 10, 60, 30))]}
    tools = ToolTasks(store.local, configure(store, SAM3), CreationToolAssets(store),
                      transport=httpx.MockTransport(segmentation_server(log, answers)), projects=store)
    preview = asyncio.run(tools.selection_preview(project_id, {'sourceAssetId': source}, session))
    assert preview['sourceAssetId'] == source and (preview['width'], preview['height']) == (64, 48)
    assert [item['label'] for item in preview['instances']] == ['人物', '交通工具']
    assert [item['score'] for item in preview['instances']] == [0.9, 0.8]
    mask = Image.open(io.BytesIO(base64.b64decode(preview['instances'][0]['maskDataUrl'].split(',', 1)[1])))
    assert mask.mode == 'RGBA' and mask.getpixel((10, 20)) == (255, 255, 255, 255)
    assert mask.getpixel((50, 20))[3] == 0
    with store.local.transaction() as db:
        directory = store._find(db, project_id)[0]
    assert set(tools.assets._records(directory, project_id)) == {source}
    assert not child(directory, 'tool-tasks').exists() and tools.catalog()['selectionPreview']['available']


def test_selection_preview_checks_source_authority_and_box_bounds(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'blue.png', png())
    log = []
    tools = ToolTasks(store.local, configure(store, SAM3), CreationToolAssets(store),
                      transport=httpx.MockTransport(segmentation_server(log, {})), projects=store)
    with pytest.raises(ProjectError):
        asyncio.run(tools.selection_preview(project_id, {'sourceAssetId': source}, str(uuid4())))
    with pytest.raises(ProjectError, match='来源图片不存在'):
        asyncio.run(tools.selection_preview(project_id, {'sourceAssetId': str(uuid4())}, session))
    with pytest.raises(ProjectError, match='选框必须位于原图内'):
        asyncio.run(tools.selection_preview(project_id, {'sourceAssetId': source,
                    'boxes': [{'x': 60, 'y': 0, 'width': 20, 'height': 10}]}, session))
    assert not log


def test_selection_preview_cancellation_closes_upstream_work(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'blue.png', png())

    async def check():
        entered, cancelled = asyncio.Event(), asyncio.Event()

        async def provider(_):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        tools = ToolTasks(store.local, configure(store, SAM3), CreationToolAssets(store),
                          transport=httpx.MockTransport(provider), projects=store)
        preview = asyncio.create_task(tools.selection_preview(project_id, {'sourceAssetId': source, 'prompt': 'person'}, session))
        await asyncio.wait_for(entered.wait(), 2)
        preview.cancel()
        with pytest.raises(asyncio.CancelledError):
            await preview
        assert cancelled.is_set() and not tools.jobs
    asyncio.run(check())


def test_cutout_applies_exact_user_mask_without_any_model(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'blue.png', png())
    mask = upload(store, project_id, session, 'mask.png', base64.b64decode(box_mask((64, 48), (10, 8, 30, 32))))
    task = run(store, configure(store), None, project_id, session,
               {'tool': 'cutout', 'sourceAssetIds': [source], 'maskAssetId': mask})
    assert task['status'] == 'succeeded' and task['requires'] == []
    result = output_rgba(store, project_id, task)
    assert result.getpixel((10, 8)) == (0, 0, 255, 255)
    assert result.getpixel((9, 8))[3] == 0 and result.getpixel((30, 20))[3] == 0


def test_gpt_image_is_never_used_as_a_cutout_matte(project):
    # gpt-image edits redraw and move the subject, so its alpha would not match the source pixels.
    store, project_id, session = project
    configs = ModelConfigs(store.local.repository)
    configs.save('image', 'https://api.openai.com/v1', 'gpt-image-2', 'sk-test', protocol='openai')
    source = upload(store, project_id, session, 'blue.png', png())
    calls = []
    transport = httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(500))
    with pytest.raises(ProjectError, match='主体抠图'):
        run(store, configs, transport, project_id, session, {'tool': 'cutout', 'sourceAssetIds': [source]})
    # A painted selection still cuts out locally, without calling the image service.
    mask = upload(store, project_id, session, 'mask.png', base64.b64decode(box_mask((64, 48), (10, 8, 30, 32))))
    task = run(store, configs, transport, project_id, session,
               {'tool': 'cutout', 'sourceAssetIds': [source], 'maskAssetId': mask})
    assert task['status'] == 'succeeded' and task['requires'] == [] and not calls


def test_cutout_uses_sam_when_no_rgba_editor_is_configured(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'blue.png', png())
    log = []
    task = run(store, configure(store, SAM3), httpx.MockTransport(segmentation_server(log, {'person': [(0.9, (10, 8, 30, 32))]})),
               project_id, session, {'tool': 'cutout', 'sourceAssetIds': [source], 'parameters': {'prompt': '人物'}})
    assert task['status'] == 'succeeded' and task['requires'] == ['image.segment']
    assert log == ['person'] and output_rgba(store, project_id, task).getpixel((20, 20)) == (0, 0, 255, 255)
    assert output_rgba(store, project_id, task).getpixel((5, 5))[3] == 0


@pytest.mark.parametrize('mode', [None, 'annotation', 'selection'])
def test_smart_edit_uses_the_active_mode_and_retains_legacy_combined_edits(project, mode):
    store, project_id, session = project
    source = upload(store, project_id, session, 'blue.png', png())
    annotation = upload(store, project_id, session, 'marked.png', png(color='green'))
    mask = upload(store, project_id, session, 'mask.png', base64.b64decode(box_mask((64, 48), (10, 8, 30, 32))))
    calls = []
    parameters = {'prompt': '改成红色', 'annotationDocument': json.dumps({'strokes': [{'tool': 'text', 'text': '画笔说明'}]})}
    if mode is not None:
        parameters['editMode'] = mode
    task = run(store, configure(store, ('image', 'http://gpu:8210/v1', 'Qwen/Qwen-Image-2.1')),
               httpx.MockTransport(images_server(calls)), project_id, session,
               {'tool': 'smart-edit', 'sourceAssetIds': [source], 'maskAssetId': mask,
                'annotationAssetId': annotation, 'parameters': parameters})
    assert task['status'] == 'succeeded', task['error']
    assert calls[0].count(b'name="image"') == (1 if mode == 'selection' else 2)
    assert ('画笔说明'.encode() in calls[0]) == (mode != 'selection')
    assert ('逐像素对齐'.encode() in calls[0]) == (mode != 'annotation')
    result = output_rgba(store, project_id, task)
    assert result.getpixel((20, 20)) == (255, 0, 0, 255)
    outside = (255, 0, 0, 255) if mode == 'annotation' else (0, 0, 255, 255)
    assert result.getpixel((9, 8)) == outside and result.getpixel((30, 20)) == outside


def test_smart_edit_reads_editor_text_strokes_and_honours_selected_model(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'blue.png', png())
    configs = configure(store, ZIMAGE)
    chosen = configs.save('image', 'http://gpu:8210/v1', 'Qwen/Qwen-Image-2.1', '', connection_type='self_hosted', protocol='openai')
    calls = []
    document = {'version': 1, 'sourceNodeId': str(uuid4()), 'width': 64, 'height': 48,
                'strokes': [{'tool': 'text', 'text': '  换成红色外套  ', 'points': [{'x': 20, 'y': 20}], 'size': 20, 'color': '#fff'}]}
    task = run(store, configs, httpx.MockTransport(images_server(calls)), project_id, session,
               {'tool': 'smart-edit', 'sourceAssetIds': [source], 'modelConfigIds': {'image.edit': chosen['id']},
                'parameters': {'annotationDocument': json.dumps(document)}})
    assert task['status'] == 'succeeded', task['error']
    assert '换成红色外套'.encode() in calls[0] and b'Qwen/Qwen-Image-2.1' in calls[0]
    assert task['modelConfigIds'] == {'image.edit': chosen['id']}


def test_selection_api_uses_owned_source_and_accepts_only_supported_prompts(project, monkeypatch):
    from fastapi.testclient import TestClient
    from opendirector.domain.providers.capabilities import Segment
    from opendirector.integrations.model_adapters import VllmOmniSegmentation
    from opendirector_api.main import create_app

    store, project_id, session = project
    source = upload(store, project_id, session, 'blue.png', png())
    configure(store, SAM3)
    calls = []

    async def segment(self, config, request):
        calls.append(request)
        return [Segment(base64.b64decode(box_mask((64, 48), (12, 10, 30, 30))), (12, 10, 30, 30), 0.9)]

    monkeypatch.setattr(VllmOmniSegmentation, 'segment', segment)
    with TestClient(create_app(store.local), headers={'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}) as client:
        path = f'/api/creation/projects/{project_id}/image-selections'
        response = client.post(path, json={'sourceAssetId': source, 'boxes': [{'x': 10, 'y': 8, 'width': 22, 'height': 24}]})
        assert response.status_code == 200, response.text
        assert response.json()['instances'][0]['box'] == {'x': 12, 'y': 10, 'width': 18, 'height': 20}
        assert calls[0].boxes == ((10.0, 8.0, 32.0, 32.0),)
        assert client.post(path, json={'sourceAssetId': source, 'points': [[12, 12]]}).status_code == 422
        assert client.post(path, json={'sourceAssetId': source, 'boxes': [{'x': 0, 'y': 0, 'width': -1, 'height': 4}]}).status_code == 422
        assert client.post(path, json={'sourceAssetId': source}, headers={'X-OpenDirector-Session': str(uuid4())}).status_code == 409
    assert len(calls) == 1


def tracking_server(log, *, empty=False):
    def handle(request):
        body = request.read()
        assert request.url.path == '/v1/videos/segmentations'
        log.append(body.split(b'name="prompt"\r\n\r\n', 1)[1].split(b'\r\n', 1)[0].decode())
        # Left half of a 64x36 frame, column-major and starting with a background run.
        instance = {'id': 0, 'score': 0.9, 'box': [0, 0, 32, 36], 'mask': {'size': [36, 64], 'counts': [0, 32 * 36, 32 * 36]}}
        frames = [{'frame_index': index, 'instances': [] if empty else [instance]} for index in range(24)]
        return httpx.Response(200, json={'width': 64, 'height': 36, 'num_frames': 24, 'fps': 24.0, 'objects': [], 'frames': frames})
    return handle


def probe(path, entries, *options):
    value = json.loads(subprocess.run(['ffprobe', '-v', 'error', *options, '-select_streams', 'v:0', '-show_entries', entries, '-of', 'json', str(path)],
                                      capture_output=True, check=True).stdout)
    return value['streams'][0] | value.get('format', {})


def test_video_matting_keeps_the_tracked_subject_over_the_chosen_background(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1))
    log = []
    configs = configure(store, SAM3)
    task = run(store, configs, httpx.MockTransport(tracking_server(log)), project_id, session,
               {'tool': 'video-matting', 'sourceAssetIds': [source], 'parameters': {'background': 'green'}})
    assert task['status'] == 'succeeded', task['error']
    assert log == ['person'] and task['outputs'][0]['type'] == 'video/mp4'
    with store.local.transaction() as db:
        directory = store._find(db, project_id)[0]
    path = tmp_path / ('output.' + task['outputs'][0]['type'].split('/')[-1])
    path.write_bytes(CreationToolAssets(store).read_bytes(project_id, task['outputs'][0]['id']))
    frame = Image.open(io.BytesIO(subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-frames:v', '1', '-f', 'image2', '-c:v', 'png', 'pipe:1'],
                                                 capture_output=True, check=True).stdout)).convert('RGB')
    red, green, blue = frame.getpixel((58, 18))
    assert green > 200 and red < 60 and blue < 60  # The untracked right half is green screen.
    task = run(store, configs, httpx.MockTransport(tracking_server(log)), project_id, session,
               {'tool': 'video-matting', 'sourceAssetIds': [source], 'parameters': {'background': 'transparent', 'prompt': '猫咪'}})
    assert task['status'] == 'succeeded', task['error']
    assert log[-1] == 'cat' and task['outputs'][0]['type'] == 'video/webm'
    path = tmp_path / ('output.' + task['outputs'][0]['type'].split('/')[-1])
    path.write_bytes(CreationToolAssets(store).read_bytes(project_id, task['outputs'][0]['id']))
    assert probe(path, 'stream_tags=alpha_mode').get('tags', {}).get('alpha_mode') == '1'
    task = run(store, configs, httpx.MockTransport(tracking_server(log, empty=True)), project_id, session,
               {'tool': 'video-matting', 'sourceAssetIds': [source], 'parameters': {'background': 'black'}})
    assert task['status'] == 'failed' and '没有识别到「人物」' in task['error']
    assert task['errorDetails'] == {'code': 'tool_no_video_match', 'params': {'label': '人物'}}


def configure_depth(store):
    configs = ModelConfigs(store.local.repository)
    configs.save(*VDA, '', connection_type='self_hosted', protocol='vllm_omni_depth')
    return configs


def depth_server(log, tmp_path, *, metric=False, shade=40, meters=(0.0, 1.0), extra_frames=0):
    """Answers /videos/depth with a flat gray clip of the uploaded clip's size and frame count."""
    def handle(request):
        assert request.url.path == '/v1/videos/depth'
        body = request.read()
        boundary = request.headers['content-type'].split('boundary=', 1)[1].encode()
        fields, clip = {}, None
        for part in body.split(b'--' + boundary)[1:-1]:
            head, _, value = part.partition(b'\r\n\r\n')
            name = head.split(b'name="', 1)[1].split(b'"', 1)[0].decode()
            if name == 'video':
                clip = value[:-2]
            else:
                fields[name] = value[:-2].decode()
        path = tmp_path / f'upload-{len(log)}.mp4'
        path.write_bytes(clip)
        info = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-select_streams', 'v:0', '-show_entries',
                                          'stream=width,height,nb_read_frames', '-of', 'json', str(path)],
                                         capture_output=True, check=True).stdout)['streams'][0]
        log.append({**fields, 'width': info['width'], 'height': info['height'], 'frames': int(info['nb_read_frames'])})
        color = f'0x{shade:02x}{shade:02x}{shade:02x}'
        video = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f"color=c={color}:size={info['width']}x{info['height']}:rate=24",
                                '-frames:v', str(int(info['nb_read_frames']) + extra_frames), '-pix_fmt', 'yuv420p', '-f', 'mp4',
                                '-movflags', 'frag_keyframe+empty_moov', 'pipe:1'], capture_output=True, check=True).stdout
        return httpx.Response(200, json={'width': info['width'], 'height': info['height'], 'num_frames': int(info['nb_read_frames']),
                                         'fps': 24.0, 'metric': metric, 'depth_min': meters[0], 'depth_max': meters[1],
                                         'video': base64.b64encode(video).decode(), 'depth': None})
    return handle


def first_frame(store, project_id, task, tmp_path):
    path = tmp_path / 'depth.mp4'
    path.write_bytes(CreationToolAssets(store).read_bytes(project_id, task['outputs'][0]['id']))
    frame = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-frames:v', '1', '-f', 'image2', '-c:v', 'png', 'pipe:1'],
                           capture_output=True, check=True).stdout
    return Image.open(io.BytesIO(frame)).convert('L')


def test_depth_capture_is_available_only_with_a_depth_model(project):
    store, _, _ = project
    tools = {item['id']: item for item in ToolTasks(store.local, configure(store, H3), None, projects=store).catalog()['tools']}
    assert not tools['video-depth-capture']['available'] and '深度动作捕捉' in tools['video-depth-capture']['reason']
    catalog = ToolTasks(store.local, configure_depth(store), None, projects=store).catalog()
    tools = {item['id']: item for item in catalog['tools']}
    assert tools['video-depth-capture']['available']
    assert tools['video-depth-capture']['models']['video.motion_capture'][0]['label'] == 'Video-Depth-Anything-Small'
    # A depth service never offers generation.
    assert [model['label'] for model in catalog['capabilities'].get('video.generate', [])] == ['MiniMax-H3']


@pytest.mark.parametrize('exception, state', [
    (httpx.ConnectError, 'failed'), (httpx.ConnectTimeout, 'failed'), (httpx.PoolTimeout, 'failed'),
    (httpx.ReadTimeout, 'unknown'), (httpx.WriteError, 'unknown'),
])
def test_depth_connection_failure_is_distinct_from_unknown_submission(project, exception, state):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1))
    calls = []

    def offline(request):
        calls.append(request.url.path)
        raise exception('transport unavailable', request=request)

    task = run(store, configure_depth(store), httpx.MockTransport(offline), project_id, session,
               {'tool': 'video-depth-capture', 'sourceAssetIds': [source], 'parameters': {'resolution': '480P'}})
    assert calls == ['/v1/videos/depth']
    assert task['status'] == 'failed' and task['modelCalls'][0]['state'] == state
    assert (task['errorDetails']['code'] == 'tool_depth_unreachable') == (state == 'failed')
    assert ('提交结果不明' in task['error']) == (state == 'unknown')


def test_depth_capture_sends_the_clip_at_the_chosen_resolution(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1, size='1280x720'))
    log = []
    configs = configure_depth(store)
    task = run(store, configs, httpx.MockTransport(depth_server(log, tmp_path)), project_id, session,
               {'tool': 'video-depth-capture', 'sourceAssetIds': [source], 'parameters': {'resolution': '480P'}})
    assert task['status'] == 'succeeded', task['error']
    assert log == [{'model': VDA[2], 'max_res': '-1', 'colormap': 'grayscale', 'width': 854, 'height': 480, 'frames': 24}]
    output = task['outputs'][0]
    assert output['type'] == 'video/mp4' and (output['width'], output['height']) == (854, 480)
    assert output['title'] == '深度动作捕捉 480P' and task['modelConfigIds'].keys() == {'video.motion_capture'}
    assert first_frame(store, project_id, task, tmp_path).getpixel((427, 240)) < 60  # Relative depth is already near-bright.
    # A source below the target keeps its own size.
    small = upload(store, project_id, session, 'small.mp4', sound_mp4(1, size='64x36'))
    task = run(store, configs, httpx.MockTransport(depth_server(log, tmp_path)), project_id, session,
               {'tool': 'video-depth-capture', 'sourceAssetIds': [small], 'parameters': {'resolution': '720P'}})
    assert task['status'] == 'succeeded', task['error']
    assert (log[-1]['width'], log[-1]['height']) == (64, 36) and task['outputs'][0]['title'] == '深度动作捕捉 720P'


@pytest.mark.parametrize(('shade', 'low', 'high'), [(0, 245, 256), (128, 50, 80), (255, 0, 12)])
def test_depth_capture_turns_metric_depth_into_inverse_depth(project, tmp_path, shade, low, high):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1))
    server = depth_server([], tmp_path, metric=True, shade=shade, meters=(1.0, 3.0))
    task = run(store, configure_depth(store), httpx.MockTransport(server), project_id, session,
               {'tool': 'video-depth-capture', 'sourceAssetIds': [source], 'parameters': {'resolution': '480P'}})
    assert task['status'] == 'succeeded', task['error']
    # Gray 128 is about 2 m between 1 and 3 m: inverse depth puts it at a quarter, not half, of the range.
    assert low <= first_frame(store, project_id, task, tmp_path).getpixel((32, 18)) < high


def test_depth_capture_rejects_long_clips_and_unknown_resolutions_before_calling_the_model(project, tmp_path):
    store, project_id, session = project
    configs = configure_depth(store)
    log = []
    long = upload(store, project_id, session, 'long.mp4', mp4(31))
    task = run(store, configs, httpx.MockTransport(depth_server(log, tmp_path)), project_id, session,
               {'tool': 'video-depth-capture', 'sourceAssetIds': [long], 'parameters': {'resolution': '480P'}})
    assert task['status'] == 'failed' and '不超过 30 秒' in task['error']
    short = upload(store, project_id, session, 'short.mp4', mp4(1))
    task = run(store, configs, httpx.MockTransport(depth_server(log, tmp_path)), project_id, session,
               {'tool': 'video-depth-capture', 'sourceAssetIds': [short], 'parameters': {'resolution': '1080P'}})
    assert task['status'] == 'failed' and '不在可选范围内' in task['error']
    assert log == []


def configure_structure_reference(store):
    configs = configure(store, SAM3)
    configs.save(*VDA, '', connection_type='self_hosted', protocol='vllm_omni_depth')
    return configs


def uploaded_frames(request, tmp_path, name):
    boundary = request.headers['content-type'].split('boundary=', 1)[1].encode()
    part = next(item for item in request.read().split(b'--' + boundary) if b'name="video"' in item.split(b'\r\n\r\n', 1)[0])
    path = tmp_path / name
    path.write_bytes(part.partition(b'\r\n\r\n')[2][:-2])
    return int(probe(path, 'stream=nb_read_frames', '-count_frames')['nb_read_frames'])


def structure_reference_server(prompts, depths, tmp_path, *, empty=False, extra_tracked_frames=0, extra_depth_frames=0):
    depth = depth_server(depths, tmp_path, extra_frames=extra_depth_frames)

    def track(request):
        prompt = request.read().split(b'name="prompt"\r\n\r\n', 1)[1].split(b'\r\n', 1)[0].decode()
        count = uploaded_frames(request, tmp_path, f'tracked-{len(prompts)}.mp4') + extra_tracked_frames
        prompts.append(prompt)
        instance = {'id': 0, 'score': 0.9, 'box': [0, 0, 32, 36], 'mask': {'size': [36, 64], 'counts': [0, 32 * 36, 32 * 36]}}
        frames = [{'frame_index': index, 'instances': [] if empty else [instance]} for index in range(count)]
        return httpx.Response(200, json={'width': 64, 'height': 36, 'num_frames': count, 'fps': 24.0, 'objects': [], 'frames': frames})
    return lambda request: (track if request.url.path == '/v1/videos/segmentations' else depth)(request)


def output_frames(store, project_id, task, tmp_path):
    path = tmp_path / f"reference-{task['id']}.mp4"
    path.write_bytes(CreationToolAssets(store).read_bytes(project_id, task['outputs'][0]['id']))
    frames = [Image.open(item).convert('RGB') for item in processing.frames_of(path, tmp_path / f"frames-{task['id']}")]
    return frames, probe(path, 'stream=r_frame_rate,codec_name:format=duration')


def structure_reference(store, configs, server, project_id, session, source, **parameters):
    return run(store, configs, httpx.MockTransport(server), project_id, session,
               {'tool': 'video-structure-reference', 'sourceAssetIds': [source], 'parameters': parameters})


@pytest.mark.parametrize(('instance', 'expected'), [({'id': 4}, ((4,),) * 24), ({}, ()), ({'id': '4'}, ())],
                         ids=['integer-identities', 'no-identities', 'non-integer-identities'])
def test_tracking_reports_identities_only_when_every_instance_has_an_integer_one(project, instance, expected):
    store, _, _ = project
    config = configure(store, SAM3).list()[0]
    config = ModelConfigs(store.local.repository).resolve(config['id'], config['kind'])

    def handle(request):
        value = {'score': 0.9, 'box': [0, 0, 32, 36], 'mask': {'size': [36, 64], 'counts': [0, 32 * 36, 32 * 36]}, **instance}
        frames = [{'frame_index': index, 'instances': [value]} for index in range(24)]
        return httpx.Response(200, json={'width': 64, 'height': 36, 'num_frames': 24, 'fps': 24.0, 'objects': [], 'frames': frames})

    tracks = asyncio.run(adapter_for(config, httpx.MockTransport(handle), 0).track(config, TrackRequest(video=b'clip', concepts=('person',))))
    assert tracks.identities == expected and len(tracks.frames) == 24


def test_structure_reference_needs_both_a_tracking_and_a_depth_model(project):
    store, _, _ = project
    tools = {item['id']: item for item in ToolTasks(store.local, configure(store, SAM3), None, projects=store).catalog()['tools']}
    assert not tools['video-structure-reference']['available']
    assert tools['video-structure-reference']['reason'] == '需要接入具备「深度动作捕捉」能力的模型。'
    tools = {item['id']: item for item in ToolTasks(store.local, configure_structure_reference(store), None, projects=store).catalog()['tools']}
    assert tools['video-structure-reference']['available']
    assert [item['capability'] for item in tools['video-structure-reference']['requires']] == ['video.matting', 'video.motion_capture']


def test_structure_reference_keeps_every_frame_and_colours_the_tracked_subject(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1))
    prompts, depths = [], []
    server = structure_reference_server(prompts, depths, tmp_path)
    task = structure_reference(store, configure_structure_reference(store), server, project_id, session, source, resolution='480P')
    assert task['status'] == 'succeeded', task['error']
    assert prompts == ['person'] and [(item['width'], item['height'], item['frames']) for item in depths] == [(64, 36, 24)]
    assert task['modelConfigIds'].keys() == {'video.matting', 'video.motion_capture'}
    output = task['outputs'][0]
    assert output['type'] == 'video/mp4' and (output['width'], output['height']) == (64, 36) and output['title'] == '结构参考 480P'
    frames, stream = output_frames(store, project_id, task, tmp_path)
    assert len(frames) == 24 and (stream['codec_name'], stream['r_frame_rate']) == ('h264', '24/1')
    for frame in (frames[0], frames[-1]):
        red, green, blue = frame.getpixel((12, 18))
        assert red > 120 and green < 70 and blue < 70
        red, green, blue = frame.getpixel((52, 18))
        assert abs(red - green) < 12 and abs(green - blue) < 12 and 90 < green < 200


def test_structure_reference_puts_a_variable_frame_rate_source_on_a_constant_timeline(project, tmp_path):
    store, project_id, session = project
    path = tmp_path / 'variable.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=64x36:rate=10:duration=2',
                    '-vf', "select='lt(n,3)+eq(n,9)+eq(n,14)+eq(n,19)'", processing._frame_sync_option(), 'passthrough',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True, capture_output=True)
    shown = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_frames', '-of', 'json', str(path)]))['frames']
    assert [float(frame['best_effort_timestamp_time']) for frame in shown] == pytest.approx([0, 0.1, 0.2, 0.9, 1.4, 1.9], abs=0.0001)
    source = upload(store, project_id, session, 'variable.mp4', path.read_bytes())
    depths = []
    server = structure_reference_server([], depths, tmp_path)
    task = structure_reference(store, configure_structure_reference(store), server, project_id, session, source)
    assert task['status'] == 'succeeded', task['error']
    frames, stream = output_frames(store, project_id, task, tmp_path)
    assert len(frames) == depths[0]['frames'] == 20 and stream['r_frame_rate'] == '10/1'
    assert float(stream['duration']) == pytest.approx(2.0, abs=0.01)


def test_structure_reference_without_a_subject_keeps_the_scene_unless_one_was_named(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1))
    configs = configure_structure_reference(store)
    prompts, depths = [], []
    server = structure_reference_server(prompts, depths, tmp_path, empty=True)
    for parameters in ({}, {'prompt': ' ，, '}):
        task = structure_reference(store, configs, server, project_id, session, source, **parameters)
        assert task['status'] == 'succeeded', task['error']
        frames, _ = output_frames(store, project_id, task, tmp_path)
        red, green, blue = frames[0].getpixel((12, 18))
        assert len(frames) == 24 and abs(red - green) < 12 and abs(green - blue) < 12
    task = structure_reference(store, configs, server, project_id, session, source, prompt='猫咪')
    assert task['status'] == 'failed' and task['errorDetails'] == {'code': 'tool_no_video_match', 'params': {'label': '猫咪'}}
    assert prompts == ['person', 'person', 'cat'] and len(depths) == 2


def test_structure_reference_can_render_subject_depth_without_publishing_intermediate_nodes(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1))
    depths = []
    task = structure_reference(store, configure_structure_reference(store),
                               structure_reference_server([], depths, tmp_path), project_id, session, source,
                               output='subject-depth')
    assert task['status'] == 'succeeded', task['error']
    assert task['outputs'][0]['title'] == '主体深度 480P' and len(task['outputs']) == 1
    frames, stream = output_frames(store, project_id, task, tmp_path)
    assert len(frames) == depths[0]['frames'] == 24 and stream['r_frame_rate'] == '24/1'
    assert max(frames[0].getpixel((8, 18))) > 0
    assert max(frames[0].getpixel((56, 18))) < 20

    no_match = structure_reference(store, configure_structure_reference(store),
                                   structure_reference_server([], [], tmp_path, empty=True), project_id, session,
                                   source, output='subject-depth')
    assert no_match['status'] == 'failed'
    assert no_match['errorDetails'] == {'code': 'tool_no_video_match', 'params': {'label': '人物'}}
    assert no_match['outputs'] == []


@pytest.mark.parametrize(('clip', 'parameters', 'code', 'text'), [
    ((31, '24'), {}, 'tool_structure_reference_duration', '不超过 30 秒'),
    ((25, '90'), {}, 'tool_structure_reference_frames', '最多处理 2048 帧'),
    ((1, '24'), {'resolution': '1080P'}, 'invalid_input', '不在可选范围内'),
    ((31, '24'), {'prompt': '三花猫'}, 'tool_structure_reference_duration', '不超过 30 秒'),
], ids=['too-long', 'too-many-frames', 'unknown-resolution', 'too-long-with-a-subject-to-translate'])
def test_structure_reference_rejects_unusable_input_before_calling_any_model(project, tmp_path, clip, parameters, code, text):
    store, project_id, session = project
    seconds, rate = clip
    data = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color=c=gray:size=64x36:rate={rate}', '-t', str(seconds),
                           '-pix_fmt', 'yuv420p', '-f', 'mp4', '-movflags', 'frag_keyframe+empty_moov', 'pipe:1'],
                          capture_output=True, check=True).stdout
    source = upload(store, project_id, session, 'clip.mp4', data)
    requests = []

    def server(request):
        requests.append(request.url.path)
        return httpx.Response(500)

    configs = configure_structure_reference(store)
    configs.save(*CHAT, '', connection_type='self_hosted', protocol='openai')
    task = structure_reference(store, configs, server, project_id, session, source, **parameters)
    assert task['status'] == 'failed' and text in task['error'] and task['errorDetails']['code'] == code
    assert requests == [] and task['outputs'] == []


@pytest.mark.parametrize(('service', 'extra'), [('tracked', 1), ('tracked', -1), ('depth', 1), ('depth', -1)])
def test_structure_reference_refuses_a_tracking_or_depth_answer_with_another_frame_count_than_the_clip(project, tmp_path, service, extra):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', mp4(1))
    depths = []
    server = structure_reference_server([], depths, tmp_path, **{f'extra_{service}_frames': extra})
    task = structure_reference(store, configure_structure_reference(store), server, project_id, session, source)
    assert task['status'] == 'failed' and task['errorDetails']['code'] == 'tool_structure_reference_misaligned' and task['outputs'] == []
    assert len(depths) == (1 if service == 'depth' else 0)


@pytest.mark.parametrize(('last', 'refused'), [(2047, False), (2048, True)], ids=['2048-frames', '2049-frames'])
def test_structure_reference_bounds_the_frames_it_sends_when_the_container_understates_its_length(project, tmp_path, monkeypatch, last, refused):
    store, project_id, session = project
    path = tmp_path / 'variable.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color=c=gray:size=64x36:rate=100:duration={(last + 1) / 100}',
                    '-vf', f"select='lt(n,8)+eq(n,{last})'", processing._frame_sync_option(), 'passthrough',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True, capture_output=True)
    source = upload(store, project_id, session, 'variable.mp4', path.read_bytes())
    stated = processing.video_info
    monkeypatch.setattr(processing, 'video_info', lambda clip: {**stated(clip), 'duration': 10.0})
    requests = []

    def server(request):
        requests.append((request.url.path, uploaded_frames(request, tmp_path, 'sent.mp4')))
        return httpx.Response(500)

    configs = configure_structure_reference(store)
    configs.save(*CHAT, '', connection_type='self_hosted', protocol='openai')
    task = structure_reference(store, configs, server, project_id, session, source, **({'prompt': '三花猫'} if refused else {}))
    assert task['status'] == 'failed' and task['outputs'] == []
    if refused:
        assert task['errorDetails']['code'] == 'tool_structure_reference_frames' and requests == []
    else:
        assert requests == [('/v1/videos/segmentations', 2048)]


def test_structure_reference_runs_from_the_agent_tools_and_publishes_a_video_node(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1))
    configs = configure_structure_reference(store)
    assets = CreationToolAssets(store)
    transport = httpx.MockTransport(structure_reference_server([], [], tmp_path))

    async def go():
        service = ToolTasks(store.local, configs, assets, transport=transport, poll_interval=0, projects=store)
        agent = AgentTools(store, SimpleNamespace(tool_tasks=service), configs)

        async def call(name, **arguments):
            return await agent.execute(UUID(project_id), uuid4(), session, str(uuid4()), name, arguments, [], None)
        try:
            task_id = str(uuid4())
            arguments = dict(taskId=task_id, sourceAssetId=source, resolution='480P', subjects='person, dog', output='subject-depth')
            assert (await call('video_structure_reference', **arguments))['status'] in {'queued', 'running'}
            await asyncio.gather(*service.jobs.values())
            done = await call('structure_reference_task', taskId=task_id, action='get')
            assert done['status'] == 'succeeded', done
            assert done['tool'] == 'video-structure-reference' and done['parameters'] == {'resolution': '480P', 'prompt': 'person, dog', 'output': 'subject-depth'}
            assert (await call('video_structure_reference', **arguments))['outputs'] == done['outputs'] and len(service.list(project_id)) == 1
            output = done['outputs'][0]
            assert output['type'] == 'video/mp4' and (output['width'], output['height']) == (64, 36)
            assert (await call('structure_reference_task', taskId=task_id, action='publish'))['placement'] == 'placed'
            placed = [item for item in store.snapshot(project_id).canvasItems if item.kind == 'video']
            assert [str(item.binding.objectRef.assetId) for item in placed] == [output['id']]
            with pytest.raises(ProjectError, match='Select a video compression task.'):
                await call('compression_task', taskId=task_id, action='get')
            compression = str(uuid4())
            await call('video_compress', taskId=compression, sourceAssetId=source, preset='preview')
            await asyncio.gather(*service.jobs.values())
            with pytest.raises(ProjectError, match='Select a structure reference task.'):
                await call('structure_reference_task', taskId=compression, action='publish')
            waiting = str(uuid4())
            await call('video_structure_reference', taskId=waiting, sourceAssetId=source, resolution='720P')
            await call('structure_reference_task', taskId=waiting, action='cancel')
            await asyncio.gather(*service.jobs.values(), return_exceptions=True)
            assert (await call('structure_reference_task', taskId=waiting, action='get'))['status'] == 'cancelled'
        finally:
            await service.close()
    asyncio.run(go())


def test_agent_video_tools_share_submission_status_and_publish_validation(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1))
    configs = configure_structure_reference(store)
    transport = httpx.MockTransport(structure_reference_server([], [], tmp_path))

    async def go():
        service = ToolTasks(store.local, configs, CreationToolAssets(store), transport=transport, poll_interval=0, projects=store)
        agent = AgentTools(store, SimpleNamespace(tool_tasks=service), configs)

        async def call(name, **arguments):
            return await agent.execute(UUID(project_id), uuid4(), session, str(uuid4()), name, arguments, [], None)
        try:
            mask_id, depth_id, composite_id = (str(uuid4()) for _ in range(3))
            assert (await call('video_matting', taskId=mask_id, sourceAssetId=source, background='mask'))['status'] in {'queued', 'running'}
            assert (await call('video_depth_capture', taskId=depth_id, sourceAssetId=source))['status'] in {'queued', 'running'}
            await asyncio.gather(*service.jobs.values())
            mask_task = await call('matting_task', taskId=mask_id, action='get')
            depth_task = await call('depth_capture_task', taskId=depth_id, action='get')
            assert mask_task['status'] == depth_task['status'] == 'succeeded'
            assert mask_task['videoRole'] == 'mask' and depth_task['videoRole'] == 'depth'
            composite = await call('video_mask_composite', taskId=composite_id,
                                   sourceAssetIds=[depth_task['outputs'][0]['id'], mask_task['outputs'][0]['id']])
            assert composite['status'] in {'queued', 'running'}
            await asyncio.gather(*service.jobs.values())
            done = await call('mask_composite_task', taskId=composite_id, action='get')
            def frame_count(task):
                path = tmp_path / f"{task['tool']}.mp4"
                path.write_bytes(CreationToolAssets(store).read_bytes(project_id, task['outputs'][0]['id']))
                return processing.frame_count(path)

            counts = {'depth': frame_count(depth_task), 'mask': frame_count(mask_task)}
            assert done['status'] == 'succeeded', (done.get('error'), counts)
            assert done['parameters'] == {'stretch': False}
            assert frame_count(done) == counts['depth'] == counts['mask'] == 24, counts
            for task_name, task_id in (('matting_task', mask_id), ('depth_capture_task', depth_id), ('mask_composite_task', composite_id)):
                assert (await call(task_name, taskId=task_id, action='publish'))['placement'] == 'placed'
        finally:
            await service.close()
    asyncio.run(go())


@pytest.mark.parametrize(('tool', 'source_count'), [
    ('video-matting', 2), ('video-depth-capture', 2), ('video-structure-reference', 2),
    ('video-blockout', 2), ('video-mask-composite', 1), ('video-mask-composite', 3),
])
def test_scoped_video_tools_reject_extra_or_missing_sources_before_model_calls(project, tool, source_count):
    store, project_id, session = project
    configs = configure_structure_reference(store)
    source_ids = [upload(store, project_id, session, f'source-{index}.mp4', mp4(1)) for index in range(3)]
    value = {'id': str(uuid4()), 'tool': tool, 'sourceAssetIds': source_ids[:source_count], 'parameters': {}}

    async def go():
        service = ToolTasks(store.local, configs, CreationToolAssets(store), projects=store)
        try:
            with pytest.raises(ProjectError) as error:
                await service.submit(project_id, value, session)
            assert error.value.code == 'tool_source_count'
            assert service.list(project_id) == [] and not service.jobs
        finally:
            await service.close()
    asyncio.run(go())


def test_scoped_video_tools_reject_a_non_video_secondary_source(project):
    store, project_id, session = project
    configs = configure(store)
    video = upload(store, project_id, session, 'source.mp4', mp4(1))
    image = upload(store, project_id, session, 'image.png', png())

    async def go():
        service = ToolTasks(store.local, configs, CreationToolAssets(store), projects=store)
        try:
            with pytest.raises(ProjectError) as error:
                await service.submit(project_id, {'id': str(uuid4()), 'tool': 'video-mask-composite',
                    'sourceAssetIds': [video, image], 'parameters': {}}, session)
            assert error.value.code == 'tool_source_kind'
            assert service.list(project_id) == [] and not service.jobs
        finally:
            await service.close()
    asyncio.run(go())


def test_a_bitrate_ceiling_bounds_the_size_of_an_encoded_frame_sequence(tmp_path):
    for index in range(48):
        Image.frombytes('RGB', (320, 180), random.randbytes(320 * 180 * 3)).save(tmp_path / f'{index:05d}.png', compress_level=1)
    pattern = str(tmp_path / '%05d.png')
    free = processing.encode_frames(pattern, 24, tmp_path / 'free.mp4', crf=20)
    capped = processing.encode_frames(pattern, 24, tmp_path / 'capped.mp4', crf=20, max_megabits=1)
    assert len(capped) < len(free) / 2 and len(capped) < 2 * 1_000_000 / 8 * 2


def test_cancel_drains_an_inflight_write_so_the_task_never_stays_running(project):
    """A cancelled task must not be resurrected by the write it interrupted."""
    store, project_id, session = project
    configs = configure(store, H3)
    source = upload(store, project_id, session, 'poster.png', png((64, 36)))
    log = []

    async def cancel():
        tools = ToolTasks(store.local, configs, CreationToolAssets(store),
                          transport=httpx.MockTransport(video_server(log, hold=True)), poll_interval=0.01, projects=store)
        write = tools._write
        running = asyncio.Event()

        def slow_write(directory, task):
            if task.get('status') == 'running':
                running.set()
                time.sleep(0.2)  # Still on disk when the cancellation arrives.
            write(directory, task)

        tools._write = slow_write
        submitted = await tools.submit(project_id, {'id': str(uuid4()), 'tool': 'dynamic-poster',
                                                    'sourceAssetIds': [source], 'parameters': {}}, session)
        while not running.is_set():
            await asyncio.sleep(0.01)
        cancelled = await tools.cancel(project_id, submitted['id'], session)
        await asyncio.sleep(0.4)  # Any stale receipt would land in this window.
        return cancelled, tools.get(project_id, submitted['id'], session)

    cancelled, final = asyncio.run(cancel())
    assert cancelled['status'] == 'cancelled'
    assert final['status'] == 'cancelled', final['status']
    assert final['finishedAt'] == cancelled['finishedAt']


@pytest.mark.parametrize('box', [
    {'x': 32, 'y': 0, 'width': 33, 'height': 36},
    {'x': 0, 'y': 0, 'width': 64, 'height': 37},
    {'x': -1, 'y': 0, 'width': 32, 'height': 36},
])
def test_video_edit_rejects_out_of_bounds_selection_before_acceptance(project, box):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', mp4())
    service = ToolTasks(store.local, configure(store, H3), CreationToolAssets(store), projects=store)
    before = store.snapshot(project_id)
    with pytest.raises(ProjectError, match='超出实际来源媒体'):
        asyncio.run(service.submit(project_id, dict(id=str(uuid4()), tool='video-edit',
            sourceAssetIds=[source], parameters={'prompt': 'change'}, boxes=[box]), session))
    assert service.list(project_id) == [] and not service.jobs
    assert store.snapshot(project_id) == before


def video_frame(store, project_id, task, tmp_path, seconds=0.5):
    path = tmp_path / f"frame-{task['id']}.mp4"
    path.write_bytes(CreationToolAssets(store).read_bytes(project_id, task['outputs'][0]['id']))
    data = subprocess.run(['ffmpeg', '-v', 'error', '-ss', str(seconds), '-i', str(path), '-frames:v', '1', '-f', 'image2',
                           '-c:v', 'png', 'pipe:1'], capture_output=True, check=True).stdout
    return Image.open(io.BytesIO(data)).convert('RGB')


def gray_mp4(seconds=1, size='64x36', color='0x808080'):
    return subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color=c={color}:size={size}:rate=24', '-t', str(seconds),
                           '-pix_fmt', 'yuv420p', '-f', 'mp4', '-movflags', 'frag_keyframe+empty_moov', 'pipe:1'],
                          capture_output=True, check=True).stdout


def test_video_matting_mask_is_white_on_black_for_later_steps(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1))
    task = run(store, configure(store, SAM3), httpx.MockTransport(tracking_server([])), project_id, session,
               {'tool': 'video-matting', 'sourceAssetIds': [source], 'parameters': {'background': 'mask'}})
    assert task['status'] == 'succeeded', task['error']
    assert task['outputs'][0]['title'] == '视频遮罩' and task['outputs'][0]['type'] == 'video/mp4'
    frame = video_frame(store, project_id, task, tmp_path)
    assert min(frame.getpixel((10, 18))) > 230 and max(frame.getpixel((54, 18))) < 25  # Tracked left half white.


def test_mask_composite_keeps_content_inside_the_mask_and_stretches_it(project, tmp_path):
    store, project_id, session = project
    depth = upload(store, project_id, session, 'depth.mp4', gray_mp4(1))
    # Mask: the left half white.
    mask_video = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=black:size=64x36:rate=24', '-t', '1',
                                 '-vf', 'drawbox=x=0:y=0:w=32:h=36:color=white:t=fill', '-pix_fmt', 'yuv420p', '-f', 'mp4',
                                 '-movflags', 'frag_keyframe+empty_moov', 'pipe:1'], capture_output=True, check=True).stdout
    mask = upload(store, project_id, session, 'mask.mp4', mask_video)
    configs = configure(store)
    task = run(store, configs, None, project_id, session,
               {'tool': 'video-mask-composite', 'sourceAssetIds': [depth, mask], 'parameters': {}})
    assert task['status'] == 'succeeded', task['error']
    assert task['modelConfigIds'] == {} and task['outputs'][0]['title'] == '遮罩合成'
    frame = video_frame(store, project_id, task, tmp_path)
    assert 110 < frame.getpixel((8, 18))[0] < 150 and max(frame.getpixel((56, 18))) < 20
    task = run(store, configs, None, project_id, session,
               {'tool': 'video-mask-composite', 'sourceAssetIds': [depth, mask], 'parameters': {'stretch': True}})
    assert task['status'] == 'succeeded', task['error']
    # A flat gray person is stretched to the bottom of the 50..255 control range, still distinct from black.
    frame = video_frame(store, project_id, task, tmp_path)
    assert 35 < frame.getpixel((8, 18))[0] < 70 and max(frame.getpixel((56, 18))) < 20
    with pytest.raises(ProjectError) as error:
        run(store, configs, None, project_id, session,
            {'tool': 'video-mask-composite', 'sourceAssetIds': [depth], 'parameters': {}})
    assert error.value.code == 'tool_source_count'


def test_mask_composite_rejects_a_mask_on_another_timeline(project):
    store, project_id, session = project
    depth = upload(store, project_id, session, 'depth.mp4', gray_mp4(1))
    configs = configure(store)
    # Frames are paired by index: another frame rate or length would drift the mask off the person.
    other_rate = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=white:size=64x36:rate=30', '-t', '1',
                                 '-pix_fmt', 'yuv420p', '-f', 'mp4', '-movflags', 'frag_keyframe+empty_moov', 'pipe:1'],
                                capture_output=True, check=True).stdout
    shorter = gray_mp4(0.5, color='white')
    one_frame_short = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=white:size=64x36:rate=24',
                                      '-frames:v', '23', '-pix_fmt', 'yuv420p', '-f', 'mp4',
                                      '-movflags', 'frag_keyframe+empty_moov', 'pipe:1'], capture_output=True, check=True).stdout
    for name, video, reason in (('rate.mp4', other_rate, '帧率'), ('short.mp4', shorter, '帧数'),
                                ('one-frame-short.mp4', one_frame_short, '帧数')):
        mask = upload(store, project_id, session, name, video)
        task = run(store, configs, None, project_id, session,
                   {'tool': 'video-mask-composite', 'sourceAssetIds': [depth, mask], 'parameters': {}})
        assert task['status'] == 'failed' and reason in task['error'], task['error']

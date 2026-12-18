import asyncio
import base64
import io
import json
from email.parser import BytesParser
from email.policy import default
from uuid import uuid4

import httpx
from PIL import Image
import pytest

from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from generation_helpers import new_project, prepared, tasks
from opendirector.domain.input_rules import input_rules
from opendirector.domain.projects import ProjectError
from opendirector.domain.providers.local_models import load_catalog
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations import vllm_omni_image
from opendirector.integrations.providers import GenerationProviders


pytestmark = pytest.mark.cpu

ZIMAGE = {'kind': 'image', 'url': 'http://gpu-box:8200/v1', 'modelId': 'Tongyi-MAI/Z-Image-Turbo', 'apiKey': 'token'}


def png():
    out = io.BytesIO()
    Image.new('RGB', (16, 12), 'blue').save(out, 'PNG')
    return out.getvalue()


def test_z_image_profile_accepts_one_image_and_routes_to_its_adapter():
    rules = input_rules(ZIMAGE)
    assert rules['profile'] == 'vllm-omni-image' and rules['allowedKinds'] == ['text', 'image'] and rules['maxImages'] == 1
    assert input_rules({**ZIMAGE, 'url': 'https://example.test/omni/v1', 'modelId': 'z-image-turbo'})['profile'] == 'vllm-omni-image'
    assert input_rules({**ZIMAGE, 'kind': 'video'})['profile'] == 'compatible'
    assert input_rules({**ZIMAGE, 'modelId': 'Tongyi-MAI/Z-Image'})['profile'] == 'compatible'
    providers = GenerationProviders(None)
    assert providers._profile_adapter(ZIMAGE) is providers.vllm_omni_image
    assert providers._profile_adapter({**ZIMAGE, 'protocol': 'openai', 'authMode': 'none'}) is providers.vllm_omni_image
    assert providers._profile_adapter({**ZIMAGE, 'modelId': 'other'}) is None
    with pytest.raises(ProjectError, match='只用于图片生成'):
        providers.vllm_omni_image.validate('video', ZIMAGE)


@pytest.fixture
def project(tmp_path):
    store, pid, session = new_project(tmp_path, '出图测试')
    return store, {'id': str(pid)}, session, CreationToolAssets(store)


def server(posts, reply, authorization='Bearer token'):
    def handle(request):
        assert request.headers.get('authorization') == authorization
        assert request.method == 'POST'
        if request.url.path == '/v1/images/edits':
            message = BytesParser(policy=default).parsebytes(
                ('Content-Type: ' + request.headers['content-type'] + '\r\n\r\n').encode() + request.read())
            parts = list(message.iter_parts())
            fields = {part.get_param('name', header='content-disposition'): part.get_payload(decode=True).decode()
                      for part in parts if part.get_filename() is None}
            fields['images'] = [part.get_payload(decode=True) for part in parts if part.get_filename() is not None]
            posts.append(fields)
        else:
            assert request.url.path == '/v1/images/generations'
            posts.append(json.loads(request.read()))
        return reply
    return handle


def run_image(project, reply, references=(), *, self_hosted=False, prompt='樱花校门前的少女'):
    store, value, session, _ = project
    configs = ModelConfigs(store.local.repository)
    config = (configs.save('image', ZIMAGE['url'], ZIMAGE['modelId'], '', connection_type='self_hosted') if self_hosted
              else configs.save('image', ZIMAGE['url'], ZIMAGE['modelId'], 'token', protocol='openai'))
    posts = []
    async def run():
        manager = CreationGeneration(store, configs)
        manager.provider = GenerationProviders(manager.store, httpx.MockTransport(server(posts, reply, None if self_hosted else 'Bearer token')), poll_interval=0)
        try:
            manager._launch(*prepared(manager, (store, value['id'], session), config,
                prompt=prompt, parameters=dict(aspectRatio='16:9'), references=references))
            await asyncio.gather(*(job.future for job in manager.jobs.values()))
            return tasks(manager, value['id'])[-1]
        finally:
            await manager.close()
    return asyncio.run(run()), posts


def test_generates_a_16_9_png_with_text_references_inlined(project):
    store, value, session, _ = project
    note = CreationToolAssets(store).import_file(value['id'], str(uuid4()), '角色设定.md', '黑色长发，红色领结'.encode(), session)
    reply = httpx.Response(200, json={'created': 0, 'data': [{'b64_json': base64.b64encode(png()).decode()}]})
    task, posts = run_image(project, reply, [note['id']])
    assert task['status'] == 'succeeded', (task['error'], task['errorDetails'])
    [payload] = posts
    assert {key: payload[key] for key in ('model', 'size', 'response_format', 'output_format', 'num_inference_steps', 'guidance_scale')} == {
        'model': 'Tongyi-MAI/Z-Image-Turbo', 'size': '1344x768', 'response_format': 'b64_json', 'output_format': 'png',
        'num_inference_steps': 9, 'guidance_scale': 0.0}
    # The sampling sent is the sampling the job fixed and recorded when it was accepted.
    job = project[0].snapshot(value['id']).jobs[-1]
    assert (job.execution.numInferenceSteps, job.execution.guidanceScale) == (9, 0.0)
    assert {key: job.adapterParameters[key] for key in ('num_inference_steps', 'guidance_scale')} == {'num_inference_steps': 9, 'guidance_scale': 0.0}
    assert '樱花校门前的少女' in payload['prompt'] and '黑色长发，红色领结' in payload['prompt']
    assert 'image' not in payload and 'watermark' not in payload
    asset = project[3].record(project[3].assets.get(value['id'], task['assetId']))
    assert asset['kind'] == 'image' and (asset['width'], asset['height']) == (16, 12)


def test_blank_prompt_implicitly_uses_the_connected_text_reference(project):
    store, value, session, _ = project
    note = CreationToolAssets(store).import_file(value['id'], str(uuid4()), '用例.md', '水彩风灯塔，清晨'.encode(), session)
    reply = httpx.Response(200, json={'created': 0, 'data': [{'b64_json': base64.b64encode(png()).decode()}]})
    task, posts = run_image(project, reply, [note['id']], prompt='')
    assert task['status'] == 'succeeded', (task['error'], task['errorDetails'])
    [payload] = posts
    # The text reference is the whole instruction, without a label or leading blank line.
    assert payload['prompt'] == '水彩风灯塔，清晨'


def test_only_mentioned_text_references_keep_their_label():
    from opendirector.integrations.reference_inputs import generation_references
    brief, style = str(uuid4()), str(uuid4())
    overrides = {brief: ('水彩风灯塔'.encode(), {'id': brief, 'name': '用例.md', 'type': 'text/markdown', 'fingerprint': ''}),
                 style: ('柔和粉色'.encode(), {'id': style, 'name': '风格.md', 'type': 'text/markdown', 'fingerprint': ''})}
    task = {'kind': 'image', 'projectId': str(uuid4()), 'prompt': '', 'referenceIds': [style, brief],
            'promptContent': [{'type': 'text', 'text': '按'}, {'type': 'reference', 'assetId': style, 'name': '风格.md'},
                              {'type': 'text', 'text': '画'}]}
    prepared = generation_references(None, task, ZIMAGE, overrides=overrides)
    # The @-mentioned style keeps the label its inline mention names; the connected brief does not.
    assert prepared['prompt'] == '按［参考1：风格.md］画\n\n参考1：风格.md\n柔和粉色\n\n水彩风灯塔'


def test_blank_prompt_without_a_text_reference_is_still_rejected(project):
    reply = httpx.Response(200, json={'created': 0, 'data': [{'b64_json': base64.b64encode(png()).decode()}]})
    with pytest.raises(ProjectError, match='请填写生成提示词'):
        run_image(project, reply, prompt='')


@pytest.mark.parametrize('parameters', [
    {'size': '1344x768', 'num_inference_steps': 9, 'guidance_scale': 0.0},
    {'size': '1344x768', 'num_inference_steps': 4, 'guidance_scale': 0.0},
    {'size': '1344x768'},
])
def test_sends_the_sampling_the_job_was_accepted_with(monkeypatch, parameters):
    # Execution and recovery both rebuild the request from the job's parameters. A job accepted
    # before sampling was fixed has none and keeps the service defaults instead of today's values.
    monkeypatch.setattr(vllm_omni_image, 'generation_references', lambda store, task, config: {'prompt': '灯塔', 'images': []})
    posts = []
    reply = httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(png()).decode()}]})
    generation = vllm_omni_image.VllmOmniImageGeneration(None, httpx.MockTransport(server(posts, reply)))
    asyncio.run(generation.generate({**ZIMAGE, 'protocol': 'openai'}, {'parameters': parameters}, None))
    [payload] = posts
    assert {key: payload[key] for key in ('num_inference_steps', 'guidance_scale') if key in payload} == {
        key: value for key, value in parameters.items() if key != 'size'}


@pytest.mark.parametrize('accepted', [{'num_inference_steps': 9, 'guidance_scale': 0.0}, {}])
def test_queued_job_recovery_sends_the_sampling_fixed_at_acceptance(tmp_path, monkeypatch, accepted):
    project = new_project(tmp_path)
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = configs.save('image', ZIMAGE['url'], ZIMAGE['modelId'], 'token', protocol='openai')
    monkeypatch.setattr(vllm_omni_image, 'SAMPLING', dict(accepted))  # {}: accepted before sampling was fixed
    task, _, _ = prepared(CreationGeneration(store, configs), project, config, prompt='灯塔')
    # A later release changes the values while the job is still queued.
    monkeypatch.setattr(vllm_omni_image, 'SAMPLING', {'num_inference_steps': 4, 'guidance_scale': 1.5})
    posts = []
    reply = httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(png()).decode()}]})
    async def run():
        restarted = CreationGeneration(store, configs)
        restarted.provider = GenerationProviders(restarted.store, httpx.MockTransport(server(posts, reply)), poll_interval=0)
        try:
            await restarted.recover(str(pid), task['id'])
            await asyncio.gather(*(job.future for job in list(restarted.jobs.values())))
        finally:
            await restarted.close()
    asyncio.run(run())
    [payload] = posts
    assert {key: payload[key] for key in ('num_inference_steps', 'guidance_scale') if key in payload} == accepted
    job = store.snapshot(pid).jobs[-1]
    assert job.status == 'succeeded', job.errorDetails
    assert (job.execution.numInferenceSteps, job.execution.guidanceScale) == (accepted.get('num_inference_steps'), accepted.get('guidance_scale'))


def test_one_reference_is_sent_to_the_edit_route_without_losing_its_bytes(project):
    store, value, session, _ = project
    picture = CreationToolAssets(store).import_file(value['id'], str(uuid4()), '角色.png', png(), session)
    reply = httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(png()).decode()}]})
    task, posts = run_image(project, reply, [picture['id']])
    assert task['status'] == 'succeeded'
    assert len(posts) == 1 and posts[0]['images'] == [png()]
    assert not {'num_inference_steps', 'guidance_scale'} & posts[0].keys()
    job = store.snapshot(value['id']).jobs[-1]
    assert job.execution.numInferenceSteps is None and job.execution.guidanceScale is None


def test_extra_reference_is_rejected_before_any_request(project):
    store, value, session, _ = project
    pictures = [CreationToolAssets(store).import_file(value['id'], str(uuid4()), f'{index}.png', png(), session)
                for index in range(2)]
    with pytest.raises(ProjectError, match='最多支持 1 张图片，当前为 2 张'):
        run_image(project, httpx.Response(500), [item['id'] for item in pictures])


@pytest.mark.parametrize('reply', [
    httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(b'GIF89a').decode()}]}),
    httpx.Response(200, json={'data': []}),
    httpx.Response(400, json={'error': {'message': 'size must be a multiple of 16'}}),
])
def test_bad_responses_fail_the_task(project, reply):
    task, posts = run_image(project, reply)
    assert task['status'] == 'failed' and len(posts) == 1 and task['assetId'] is None


def test_self_hosted_config_without_a_key_sends_no_authorization(project):
    reply = httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(png()).decode()}]})
    task, posts = run_image(project, reply, self_hosted=True)
    assert task['status'] == 'succeeded' and len(posts) == 1, (task['error'], task['errorDetails'])


@pytest.mark.parametrize('variant, adapter_id, steps, guidance', [
    ('8step', None, 8, 1.0), ('SFT', 'lvladikov-4step-r64', 4, 1.0), ('SFT', None, 50, 3.0),
    ('Base', 'lvladikov-base-4step-r64', 4, 1.0), ('Base', None, 50, 3.0),
])
def test_moss_sampling_matches_job_and_request(project, variant, adapter_id, steps, guidance):
    store, value, session, _ = project
    configs = ModelConfigs(store.local.repository)
    model = 'moss-image-sft-8step' if variant == '8step' else f'OpenMOSS-Team/MOSS-Image-{variant}'
    config = configs.save('image', ZIMAGE['url'], model, '', connection_type='self_hosted')
    adapters = {item['modelId']: item['optionalAdapter'] for item in load_catalog()['models'] if 'optionalAdapter' in item}
    adapter = adapters.get(config['modelId'])
    configs.running_check = lambda config_id: {'imageAdapter': adapter} if adapter_id else {}
    posts = []
    reply = httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(png()).decode()}]})

    async def run():
        manager = CreationGeneration(store, configs)
        manager.provider = GenerationProviders(manager.store, httpx.MockTransport(server(posts, reply, None)))
        try:
            task, _, _ = prepared(manager, (store, value['id'], session), config,
                                  prompt='red teapot', parameters=dict(aspectRatio='1:1'))
            await manager.recover(value['id'], task['id'])
            await asyncio.gather(*(job.future for job in manager.jobs.values()))
            return tasks(manager, value['id'])[-1]
        finally:
            await manager.close()

    task = asyncio.run(run())
    assert task['status'] == 'succeeded', task['error']
    job = store.snapshot(value['id']).jobs[-1]
    if adapter_id:
        assert job.adapterParameters['imageAdapterId'] == adapter_id
    else:
        assert 'imageAdapterId' not in job.adapterParameters
    assert 'imageAdapterId' not in posts[0]
    assert (job.execution.numInferenceSteps, job.execution.guidanceScale) == (steps, guidance)
    for key, expected in dict(num_inference_steps=steps, guidance_scale=guidance, flow_shift=5.0).items():
        assert posts[0][key] == job.adapterParameters[key] == expected


@pytest.mark.parametrize('variant, replacement', [('SFT', None), ('Base', None), ('SFT', 'Base'), ('Base', 'SFT')])
def test_queued_moss_stops_if_adapter_changed(project, variant, replacement):
    store, value, session, _ = project
    configs = ModelConfigs(store.local.repository)
    config = configs.save('image', ZIMAGE['url'], f'OpenMOSS-Team/MOSS-Image-{variant}', '', connection_type='self_hosted')
    adapters = {item['modelId']: item['optionalAdapter'] for item in load_catalog()['models'] if 'optionalAdapter' in item}
    adapter = adapters[config['modelId']]
    configs.running_check = lambda config_id: {'imageAdapter': adapter}
    manager = CreationGeneration(store, configs)
    task, _, _ = prepared(manager, (store, value['id'], session), config, parameters=dict(aspectRatio='1:1'))
    changed = {'imageAdapter': adapters[f'OpenMOSS-Team/MOSS-Image-{replacement}']} if replacement else {}
    configs.running_check = lambda config_id: changed
    asyncio.run(manager.recover(value['id'], task['id']))
    assert not manager.jobs
    assert store.snapshot(value['id']).jobs[-1].status == 'interrupted'

import asyncio
import io
import json
import re
import wave
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from generation_helpers import command, new_project, prepared, settled
from opendirector.agent.tools import AgentTools
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.application.library.voice_library import VoiceLibrary
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.application.providers.local_engines import LocalEngines, MossEngine
from opendirector.domain.generation import GenerationError
from opendirector.domain.input_rules import input_rules
from opendirector.domain.projects import ProjectError
from opendirector.domain.providers.capabilities import SpeechRequest
from opendirector.domain.providers.zhipu_speech import ZHIPU_DEFAULT_VOICE, ZHIPU_PRESET_VOICES, is_zhipu_speech
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.chat_completions import chat_payload
from opendirector.integrations.generation_errors import provider_failure
from opendirector.integrations.model_adapters import OpenAISpeech, ZhipuSpeech, adapter_for
from opendirector.local_h3 import moss
from opendirector.local_h3.client import ComfyUIClient
from opendirector.local_h3.moss import MODEL_ID, RECIPE_ID
from PIL import Image
from test_creation_generation_service import anyio_backend  # noqa: F401

# Windows moss generation

URL = 'http://127.0.0.1:18288'


def save(configs, accelerated, config_id=None, profile='bf16'):
    capabilities = ['t2i', 'accelerated'] if accelerated else ['t2i']
    if profile != 'bf16':
        capabilities.append(profile)
    return configs.save('image', URL, MODEL_ID, '', config_id, protocol='comfyui', connection_type='self_hosted',
                        local_capabilities=capabilities)


def png():
    out = io.BytesIO()
    Image.new('RGB', (1024, 1024), 'blue').save(out, 'PNG')
    return out.getvalue()


@pytest.mark.cpu
def test_comfy_moss_saves_prompt_identity_and_png_to_project(tmp_path_factory):
    for accelerated, resume in [(False, False), (True, False), (True, True)]:
        for source in ['ui', 'agent']:
            for profile in ['bf16', 'int8', 'int8-lowvram']:
                tmp_path = tmp_path_factory.mktemp('case')
                check_comfy_moss_saves_prompt_identity_and_png_to_project(tmp_path, accelerated, resume, source, profile)


def check_comfy_moss_saves_prompt_identity_and_png_to_project(tmp_path, accelerated, resume, source, profile):
    project = new_project(tmp_path)
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = save(configs, accelerated, profile=profile)
    assert config['inputRules']['allowedKinds'] == ['text']
    assert config['inputRules']['maxImages'] == 0
    manager = CreationGeneration(store, configs)
    published = []
    manager.publish_activity = lambda pid, jid, activity: published.append(activity)
    host = SimpleNamespace(device={'platform': 'Windows', 'arch': 'AMD64'}, configs=configs, busy=lambda _: False)
    manager.local_engines = LocalEngines(MossEngine(manager.provider.comfy_moss.manager, host))
    requests = []
    graphs = []

    def handle(request):
        requests.append(request.url.path)
        if request.url.path == '/prompt':
            graphs.append(json.loads(request.content)['prompt'])
            return httpx.Response(200, json={'prompt_id': 'job-1'})
        if request.url.path == '/queue':
            assert request.method == 'GET'
            return httpx.Response(200, json={'queue_running': [],
                                             'queue_pending': [[1, 'job-1', {}, {}, []]]})
        if request.url.path == '/history/job-1':
            assert store.snapshot(pid).jobs[-1].externalTaskId == 'job-1'
            if requests.count('/history/job-1') == 1:
                return httpx.Response(200, json={})
            return httpx.Response(200, json={'job-1': {'status': {'completed': True},
                'outputs': {'40': {'images': [{'type': 'output', 'subfolder': 'od', 'filename': 'result.png'}]}}}})
        assert request.url.path == '/view'
        assert request.url.params['filename'] == 'result.png' and request.url.params['subfolder'] == 'od'
        if resume and requests.count('/view') == 1:
            return httpx.Response(200, content=b'not a PNG')
        return httpx.Response(200, content=png())

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            adapter = manager.provider.comfy_moss
            adapter.manager = SimpleNamespace(accelerated=accelerated, memory_profile=profile,
                                              client=lambda: ComfyUIClient(URL, client=http))
            adapter.poll_interval = 0
            request = command(project, config, prompt='night sky')
            if source == 'agent':
                arguments = request.model_dump(mode='json', include={'type', 'payload', 'expectedVersions'})
                receipt = await AgentTools(store, manager, configs).execute(
                    pid, uuid4(), session, 'generate', 'execute_command', arguments, [], None)
                assert receipt['status'] == 'accepted', receipt
            else:
                assert (await manager.execute(request, session=session)).status == 'accepted'
            await settled(manager)
            if resume:
                failed = store.snapshot(pid).jobs[-1]
                assert failed.status == 'failed' and failed.recovery == 'remote' and failed.asset is None
                await manager.recover(pid, str(failed.id))
                await settled(manager)
            await manager.close()

    asyncio.run(run())
    snapshot = store.snapshot(pid)
    job = snapshot.jobs[-1]
    assert job.status == 'succeeded', job.errorDetails
    assert job.inputSnapshot.model.localEngine == 'comfyui'
    assert job.inputSnapshot.model.localRecipeId == RECIPE_ID
    assert job.adopted and job.asset.assetId == snapshot.assets[-1].id
    assert job.execution.numInferenceSteps == (4 if accelerated else 50)
    assert job.execution.guidanceScale == (1.0 if accelerated else 3.0)
    expected = ['/prompt', '/history/job-1', '/queue', '/history/job-1', '/view']
    if resume:
        expected.extend(['/history/job-1', '/view'])
    assert requests == expected
    assert any(activity and activity.get('stage') == 'queued' for activity in published)
    assert all(isinstance(activity['confirmedAt'], int) for activity in published if activity)
    assert published[-1] is None
    graph, = graphs
    assert job.adapterParameters['memoryProfile'] == profile
    assert ('bf16' if profile == 'bf16' else 'int8') in graph['20']['inputs']['unet_name']
    assert ('21' in graph) == accelerated
    assert graph['32']['inputs']['noise_seed'] == job.adapterParameters['seed']
    assert graph['30']['inputs']['text'] == 'night sky'
    assert ('imageAdapterId' in job.adapterParameters) == accelerated
    assert graph['34']['class_type'] == ('ManualSigmas' if accelerated else 'BasicScheduler')


@pytest.mark.cpu
def test_comfy_moss_reports_explicit_stages_and_ignores_unproven_probes(tmp_path_factory):
    for queue_mode in ['stages', 'failed', 'malformed', 'error']:
        tmp_path = tmp_path_factory.mktemp('case')
        project = new_project(tmp_path)
        store, pid, session = project
        configs = ModelConfigs(store.local.repository)
        config = save(configs, True)
        manager = CreationGeneration(store, configs)
        published = []
        manager.publish_activity = lambda pid, jid, activity: published.append(activity)
        requests, probes = [], 0

        def handle(request):
            nonlocal probes
            requests.append(request.url.path)
            if request.url.path == '/prompt':
                return httpx.Response(200, json={'prompt_id': 'job-stages'})
            if request.url.path == '/queue':
                probes += 1
                if queue_mode == 'failed':
                    return httpx.Response(503, json={'error': 'unavailable'})
                if queue_mode == 'malformed':
                    return httpx.Response(200, json={'queue_running': 'unknown', 'queue_pending': []})
                return httpx.Response(200, json={
                    'queue_running': [[1, 'job-stages', {}, {}, []]] if probes == 2 else [],
                    'queue_pending': [[1, 'job-stages', {}, {}, []]] if probes == 1 else [],
                })
            if request.url.path == '/history/job-stages':
                if queue_mode == 'error' and requests.count('/history/job-stages') == 1:
                    return httpx.Response(200, json={'job-stages': {'status': {'status_str': 'error',
                        'messages': [['execution_error', {'exception_message': 'fixture failure'}]]}}})
                if requests.count('/history/job-stages') < 3:
                    return httpx.Response(200, json={})
                return httpx.Response(200, json={'job-stages': {'status': {'completed': True},
                    'outputs': {'40': {'images': [{'type': 'output', 'subfolder': '', 'filename': 'result.png'}]}}}})
            assert request.url.path == '/view'
            return httpx.Response(200, content=png())

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
                adapter = manager.provider.comfy_moss
                adapter.manager = SimpleNamespace(accelerated=True, memory_profile='bf16',
                                                  client=lambda: ComfyUIClient(URL, client=http))
                adapter.poll_interval = 0
                request = command(project, config, prompt='night sky')
                assert (await manager.execute(request, session=session)).status == 'accepted'
                await settled(manager)
                await manager.close()

        asyncio.run(run())
        snapshot = store.snapshot(pid)
        job = snapshot.jobs[-1]
        stages = []
        for activity in published:
            stage = activity.get('stage') if activity else None
            if stage and (not stages or stages[-1] != stage):
                stages.append(stage)
        assert requests.count('/prompt') == 1
        if queue_mode == 'stages':
            assert job.status == 'succeeded'
            assert stages == ['queued', 'running']
            assert requests.count('/queue') == 2
            assert any(activity and isinstance(activity.get('confirmedAt'), int) for activity in published)
            assert published[-1] is None
            assert job.liveStage is None and job.liveConfirmedAt is None
        elif queue_mode in {'failed', 'malformed'}:
            assert job.status == 'succeeded'
            assert stages == []
            assert requests.count('/queue') == 2
            assert any(activity and isinstance(activity.get('confirmedAt'), int) for activity in published)
            assert published[-1] is None
        else:
            assert job.status == 'failed'
            assert stages == []
            assert requests.count('/queue') == 0
            assert job.errorDetails is not None
            assert published[-1] is None


@pytest.mark.cpu
def test_comfy_moss_clears_stage_when_probe_loses_evidence(tmp_path):
    project = new_project(tmp_path)
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = save(configs, True)
    manager = CreationGeneration(store, configs)
    published = []
    manager.publish_activity = lambda pid, jid, activity: published.append(activity)
    queue_calls = history_calls = 0
    checked_cleared = []

    def handle(request):
        nonlocal queue_calls, history_calls
        if request.url.path == '/prompt':
            return httpx.Response(200, json={'prompt_id': 'job-probe'})
        if request.url.path == '/queue':
            queue_calls += 1
            if queue_calls == 1:
                return httpx.Response(200, json={'queue_running': [[1, 'job-probe', {}, {}, []]],
                                                 'queue_pending': []})
            if queue_calls == 2:
                return httpx.Response(200, json={'queue_running': [], 'queue_pending': []})
            if queue_calls == 3:
                return httpx.Response(200, json={'queue_running': 'malformed', 'queue_pending': []})
            return httpx.Response(200, json={'queue_running': [],
                                             'queue_pending': [[1, 'job-probe', {}, {}, []]]})
        if request.url.path == '/history/job-probe':
            history_calls += 1
            if history_calls in {3, 4}:
                activity = next(iter(store.execution.activity.values()), {})
                checked_cleared.append(('stage' in activity, type(activity.get('confirmedAt'))))
            if history_calls < 5:
                return httpx.Response(200, json={})
            return httpx.Response(200, json={'job-probe': {'status': {'completed': True},
                'outputs': {'40': {'images': [{'type': 'output', 'subfolder': '', 'filename': 'result.png'}]}}}})
        assert request.url.path == '/view'
        return httpx.Response(200, content=png())

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            adapter = manager.provider.comfy_moss
            adapter.manager = SimpleNamespace(accelerated=True, memory_profile='bf16',
                                              client=lambda: ComfyUIClient(URL, client=http))
            adapter.poll_interval = 0
            request = command(project, config, prompt='night sky')
            assert (await manager.execute(request, session=session)).status == 'accepted'
            await settled(manager)
            await manager.close()

    asyncio.run(run())
    job = store.snapshot(pid).jobs[-1]
    assert job.status == 'succeeded'
    assert checked_cleared == [(False, int), (False, int)]
    activities = [activity for activity in published if activity]
    stages = [activity.get('stage') for activity in activities]
    running_index = stages.index('running')
    cleared_index = next(i for i in range(running_index + 1, len(stages)) if stages[i] is None)
    assert any(stage is not None for stage in stages[cleared_index + 1:])
    assert job.liveStage is None and job.liveConfirmedAt is None
    assert published[-1] is None


@pytest.mark.cpu
def test_comfy_moss_queue_timeout_preserves_history_confirmation(tmp_path, monkeypatch):
    project = new_project(tmp_path)
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = save(configs, True)
    manager = CreationGeneration(store, configs)
    published = []
    manager.publish_activity = lambda pid, jid, activity: published.append(activity)
    import opendirector.local_h3.client as client_module
    clock = [0]
    monkeypatch.setattr(client_module, '_now_ms', lambda: clock[0])
    history_calls = queue_calls = 0

    def handle(request):
        nonlocal history_calls, queue_calls
        if request.url.path == '/prompt':
            clock[0] = 1000
            return httpx.Response(200, json={'prompt_id': 'job-clock'})
        if request.url.path == '/history/job-clock':
            history_calls += 1
            if history_calls == 1:
                clock[0] = 2000
                return httpx.Response(200, json={})
            if history_calls == 2:
                clock[0] = 63000
                return httpx.Response(200, json={})
            clock[0] = 65000
            return httpx.Response(200, json={'job-clock': {'status': {'completed': True},
                'outputs': {'40': {'images': [{'type': 'output', 'subfolder': '', 'filename': 'result.png'}]}}}})
        if request.url.path == '/queue':
            queue_calls += 1
            if queue_calls == 1:
                clock[0] = 62000
                raise httpx.ReadTimeout('slow queue probe')
            clock[0] = 64000
            return httpx.Response(200, json={'queue_running': [],
                                             'queue_pending': [[1, 'job-clock', {}, {}, []]]})
        assert request.url.path == '/view'
        return httpx.Response(200, content=png())

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            adapter = manager.provider.comfy_moss
            adapter.manager = SimpleNamespace(accelerated=True, memory_profile='bf16',
                                              client=lambda: ComfyUIClient(URL, client=http))
            adapter.poll_interval = 0
            request = command(project, config, prompt='night sky')
            assert (await manager.execute(request, session=session)).status == 'accepted'
            await settled(manager)
            await manager.close()

    asyncio.run(run())
    job = store.snapshot(pid).jobs[-1]
    assert job.status == 'succeeded'
    activities = [activity for activity in published if activity]
    assert {'confirmedAt': 2000} in activities
    assert all(activity['confirmedAt'] in {1000, 2000, 63000, 64000, 65000}
               for activity in activities)
    assert sum(activity == {'confirmedAt': 2000} for activity in activities) >= 2
    recovery = [activity for activity in activities if activity.get('stage') == 'queued']
    assert recovery[0] == {'stage': 'queued', 'confirmedAt': 64000}
    assert published[-1] is None
    assert job.liveStage is None and job.liveConfirmedAt is None


@pytest.mark.cpu
def test_moss_rejects_unmanaged_and_invalid_profiles(tmp_path_factory):
    for capabilities in [None, ['t2i', 'int4'], ['t2i', 'int8', 'int8-lowvram']]:
        tmp_path = tmp_path_factory.mktemp('case')
        store, _, _ = new_project(tmp_path)
        configs = ModelConfigs(store.local.repository)
        with pytest.raises(ProjectError):
            configs.save('image', URL, MODEL_ID, '', protocol='comfyui', connection_type='self_hosted',
                         local_capabilities=capabilities)


@pytest.mark.cpu
def test_moss_rejects_image_inputs_and_interrupts_changed_mode(tmp_path_factory):
    for accelerated, profile in [(False, 'int8'), (True, 'int8-lowvram')]:
        tmp_path = tmp_path_factory.mktemp('case')
        check_moss_rejects_image_inputs_and_interrupts_changed_mode(tmp_path, accelerated, profile)


def check_moss_rejects_image_inputs_and_interrupts_changed_mode(tmp_path, accelerated, profile):
    project = new_project(tmp_path)
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = save(configs, True, profile='int8')
    manager = CreationGeneration(store, configs)
    adapter = manager.provider.comfy_moss
    adapter.manager = SimpleNamespace(accelerated=True, memory_profile='int8', client=lambda: ComfyUIClient(URL))
    image = CreationToolAssets(store).import_file(pid, str(uuid4()), 'input.png', png(), session)
    with pytest.raises(ProjectError):
        prepared(manager, project, config, references=[image['id']])
    task, _, _ = prepared(manager, project, config)
    updated = save(configs, accelerated, config['id'], profile)
    with pytest.raises(ProjectError) as exc:
        adapter.validate('image', updated)
    assert exc.value.code == 'local_moss_mode'
    adapter.manager.accelerated = accelerated
    adapter.manager.memory_profile = profile
    asyncio.run(manager.recover(pid, task['id']))
    assert not manager.jobs
    assert store.snapshot(pid).jobs[-1].status == 'interrupted'


# Windows moss workflow

def test_moss_weight_sources_pin_revisions_and_use_comfyui_adapter():
    for artifact in (*moss.ARTIFACTS, moss.INT8):
        assert re.fullmatch('[0-9a-f]{64}', artifact.sha256)
        assert re.search(r'/resolve/[0-9a-f]{40}/', moss.url(artifact))
        assert artifact.size > 0
    for artifact in moss.ARTIFACTS[:-1]:
        assert moss.url(artifact).endswith('/' + artifact.path)
    assert moss.url(moss.ARTIFACTS[-1]).endswith('/moss_sft_4step_rank_64_lora_comfyui.safetensors')


def test_moss_api_workflow_routes_selected_sampling_to_image():
    for profile in moss.PROFILES:
        for accelerated in [False, True]:
            check_moss_api_workflow_routes_selected_sampling_to_image(accelerated, profile)


def check_moss_api_workflow_routes_selected_sampling_to_image(accelerated, profile):
    nodes = moss.workflow('一只 cat', 1024, 768, 0, accelerated, profile)
    params = moss.sampling(accelerated, profile)
    assert params['memoryProfile'] == profile

    def inputs(link, expected):
        key, slot = link
        assert slot == 0
        assert nodes[key]['class_type'] == expected
        return nodes[key]['inputs']

    decode = inputs(inputs(['40', 0], 'SaveImage')['images'], 'VAEDecode')
    assert inputs(decode['vae'], 'VAELoader')['vae_name'] == 'flux2-vae_small.safetensors'
    sampler = inputs(decode['samples'], 'SamplerCustomAdvanced')
    assert inputs(sampler['noise'], 'RandomNoise')['noise_seed'] == 0
    assert inputs(sampler['sampler'], 'KSamplerSelect')['sampler_name'] == params['sampler'] == 'euler'
    assert inputs(sampler['latent_image'], 'EmptyFlux2LatentImage') == {
        'width': 1024, 'height': 768, 'batch_size': 1,
    }
    if accelerated:
        guider = inputs(sampler['guider'], 'BasicGuider')
        assert params['guidance_scale'] == 1
        adapter = inputs(guider['model'], 'LoraLoaderModelOnly')
        assert adapter['strength_model'] == params['lora_strength'] == 1
        assert adapter['lora_name'] == 'moss_sft_4step_rank_64_lora_comfyui.safetensors'
        model = adapter['model']
        positive = guider['conditioning']
        sigmas = inputs(sampler['sigmas'], 'ManualSigmas')['sigmas']
        assert list(map(float, sigmas.split(','))) == params['sigmas'] == [1, 0.91, 0.717, 0.024, 0]
        assert len(params['sigmas']) - 1 == params['num_inference_steps'] == 4
    else:
        assert all('Lora' not in node['class_type'] for node in nodes.values())
        guider = inputs(sampler['guider'], 'CFGGuider')
        assert guider['cfg'] == params['guidance_scale'] == 3
        assert inputs(guider['negative'], 'CLIPTextEncode')['text'] == ''
        model = guider['model']
        positive = guider['positive']
        schedule = inputs(sampler['sigmas'], 'BasicScheduler')
        assert schedule['model'] == model
        assert schedule['steps'] == params['num_inference_steps'] == 50
    suffix = 'bf16' if profile == 'bf16' else 'int8_convrot'
    assert inputs(model, 'UNETLoader')['unet_name'] == f'moss_image_sft_{suffix}.safetensors'
    encode = inputs(positive, 'CLIPTextEncode')
    assert encode['text'] == '一只 cat'
    assert inputs(encode['clip'], 'CLIPLoader')['type'] == 'moss_image'


# Zhipu

# Zhipu BigModel wire contracts: GLM chat reasoning levels, GLM-TTS and the voice registry.
#
# Provider HTTP is mocked from responses recorded against the real service.


CHAT = {"modelId": "glm-5.3", "url": "https://open.bigmodel.cn/api/paas/v4"}


@pytest.mark.cpu
def test_zhipu_reasoning_effort_accepts_only_glm_levels():
    assert chat_payload(CHAT, [], "low")["reasoning_effort"] == "low"
    assert chat_payload(CHAT, [], "medium")["reasoning_effort"] == "high"
    assert chat_payload(CHAT, [], "high")["reasoning_effort"] == "max"
    assert chat_payload(CHAT, [], "xhigh")["reasoning_effort"] == "high"


@pytest.mark.cpu
def test_zhipu_auto_keeps_provider_default():
    payload = chat_payload(CHAT, [], "auto")
    assert "reasoning_effort" not in payload
    assert "thinking" not in payload


@pytest.mark.cpu
def test_zhipu_base_fields_and_other_hosts_unchanged():
    payload = chat_payload(CHAT, [{"role": "user", "content": "hi"}], "high")
    assert payload["model"] == "glm-5.3"
    assert payload["stream"] is True
    assert payload["max_tokens"] == 8192
    assert payload["messages"] == [{"role": "user", "content": "hi"}]
    other = chat_payload({"modelId": "x", "url": "https://api.example.com/v1"}, [], "medium")
    assert other["reasoning_effort"] == "medium"
    deepseek = chat_payload({"modelId": "x", "url": "https://api.deepseek.com/v1"}, [], "high")
    assert deepseek["thinking"] == {"type": "enabled"}
    assert deepseek["reasoning_effort"] == "max"


SECRET = 'zhipu-private-test-key'
BASE = 'https://open.bigmodel.cn/api/paas/v4'
CDN = 'https://bigmodel-us3-prod-voice-clone.cn-wlcb.ufileos.com/out.wav?ufileattname=a.wav'
CLONED = 'b7f05169-b935-522f-9b0a-b49336783d42'


def config(**patch):
    return {**dict(id=str(uuid4()), kind='audio', url=BASE, modelId='glm-tts', protocol='openai',
                   connectionType='api', authMode='bearer', apiKey=SECRET), **patch}


def wav(seconds=5.0, rate=24000):
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as audio:
        audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(rate)
        audio.writeframes(b'\0\0' * int(rate * seconds))
    return stream.getvalue()


class Configs:
    def __init__(self, value): self.value = value
    def resolve(self, identity, kind, *, require_running=False):
        assert identity == self.value['id'] and kind == 'audio'
        return self.value


def public(url):
    target = httpx.URL(url)
    return target, {'Host': target.netloc.decode('ascii')}, {}


def library(value, handle, resolve_public=public):
    return VoiceLibrary(Configs(value), transport=httpx.MockTransport(handle), resolve_public=resolve_public)


def listing(*private):
    return httpx.Response(200, json={'voice_list': [
        {'voice': voice, 'voice_name': name, 'voice_type': 'PRIVATE', 'download_url': CDN,
         'create_time': '2026-11-10 10:05:39'} for voice, name in private]})


@pytest.mark.cpu
def test_profile_requires_the_official_endpoint_and_model():
    value = config()
    assert is_zhipu_speech(value)
    rules = input_rules(value)
    assert rules['profile'] == 'zhipu-speech' and rules['voiceRequired'] and rules['referencesAllowed'] is False
    assert rules['maxPromptCharacters'] == 1024
    library_rules = rules['voiceLibrary']
    assert library_rules['provider'] == 'zhipu' and library_rules['canDelete']
    assert library_rules['formats'] == ['wav', 'mp3'] and library_rules['maxBytes'] == 10 * 1024 * 1024
    assert not library_rules['requiresTranscript'] and not library_rules['requiresReferenceAudio']
    # The form shows an optional transcript from this capability, never from the provider name.
    assert library_rules['acceptsTranscript']
    # The default voice is published so the client does not hardcode one.
    assert rules['defaultVoice'] == ZHIPU_DEFAULT_VOICE
    assert SECRET not in json.dumps(rules)
    assert isinstance(adapter_for(value), ZhipuSpeech)
    for patch in ({'url': 'https://open.bigmodel.cn/api/paas/v3'}, {'url': 'http://open.bigmodel.cn/api/paas/v4'},
                  {'url': 'https://bigmodel.example/api/paas/v4'}, {'modelId': 'glm-tts-clone'},
                  {'connectionType': 'self_hosted'}, {'kind': 'image'}):
        other = config(**patch)
        assert not is_zhipu_speech(other)
        assert input_rules(other)['profile'] != 'zhipu-speech'
    # A self-hosted GLM-TTS keeps the vLLM-Omni voice registry and plain speech adapter.
    local = config(url='http://gpu.test/v1', connectionType='self_hosted')
    assert input_rules(local)['voiceLibrary']['provider'] == 'vllm_omni'
    assert isinstance(adapter_for(local), OpenAISpeech)


@pytest.mark.cpu
@pytest.mark.anyio
async def test_speech_sends_wav_request_and_accepts_only_a_wave_body():
    calls = []
    def handle(request):
        calls.append(request)
        assert str(request.url) == BASE + '/audio/speech'
        assert request.headers['authorization'] == f'Bearer {SECRET}'
        assert json.loads(request.content) == dict(model='glm-tts', input='你好', voice='tongtong',
                                                   response_format='wav', stream=False, watermark_enabled=False)
        return httpx.Response(200, content=wav(.2), headers={'content-type': 'audio/wav; charset=UTF-8'})
    result = await ZhipuSpeech(httpx.MockTransport(handle)).speech(config(), SpeechRequest('你好', 'tongtong'), watermark=False)
    assert result.suffix == 'wav' and result.data[:4] == b'RIFF'
    assert len(calls) == 1


@pytest.mark.cpu
@pytest.mark.anyio
async def test_non_wave_success_is_a_protocol_failure():
    for reply in [
        httpx.Response(200, content=b'\x00\x00+\x00\xf5\x00', headers={'content-type': 'audio/pcm'}),
        httpx.Response(200, content=b'', headers={'content-type': 'audio/wav'}),
        httpx.Response(200, content=b'data: {"choices":[]}\n\n', headers={'content-type': 'text/event-stream'}),
    ]:
        await check_non_wave_success_is_a_protocol_failure(reply)


async def check_non_wave_success_is_a_protocol_failure(reply):
    with pytest.raises(GenerationError) as caught:
        await ZhipuSpeech(httpx.MockTransport(lambda _: reply)).speech(config(), SpeechRequest('你好', 'tongtong'))
    assert caught.value.details.category == 'submission_unknown' or caught.value.details.category == 'protocol'


@pytest.mark.cpu
@pytest.mark.anyio
async def test_json_error_inside_a_success_status_is_a_provider_failure():
    reply = httpx.Response(200, json={'error': {'code': '500', 'message': "Request method 'DELETE' not supported"}})
    with pytest.raises(GenerationError) as caught:
        await ZhipuSpeech(httpx.MockTransport(lambda _: reply)).speech(config(), SpeechRequest('你好', 'tongtong'))
    assert caught.value.details.providerCode == '500'


@pytest.mark.cpu
@pytest.mark.anyio
async def test_provider_errors_are_classified():
    for status, body, category in [
        (429, {'error': {'code': '1113', 'message': '余额不足或无可用资源包,请充值。'}}, 'quota'),
        (400, {'error': {'code': '1214', 'message': '音色不存在'}}, 'input'),
        (401, {'error': {'code': '1000', 'message': '身份验证失败。'}}, 'authentication'),
    ]:
        await check_provider_errors_are_classified(status, body, category)


async def check_provider_errors_are_classified(status, body, category):
    with pytest.raises(GenerationError) as caught:
        await ZhipuSpeech(httpx.MockTransport(lambda _: httpx.Response(status, json=body))).speech(
            config(), SpeechRequest('你好', 'tongtong'))
    assert caught.value.details.category == category
    assert SECRET not in str(caught.value)


@pytest.mark.cpu
def test_quota_is_not_a_rate_limit_and_missing_voice_is_readable():
    quota = provider_failure({'error': {'code': '1113', 'message': '余额不足或无可用资源包,请充值。'}}, stage='submit', http_status=429)
    assert quota.details.category == 'quota'
    missing = provider_failure({'error': {'code': '1214', 'message': '音色不存在'}}, stage='submit', http_status=400)
    assert missing.details.message == '所选音色不存在或不可用。'


@pytest.mark.cpu
@pytest.mark.anyio
async def test_invalid_input_never_reaches_the_provider():
    for text, voice, code in [
        ('', 'tongtong', 'zhipu_speech_text'), ('字' * 1025, 'tongtong', 'zhipu_speech_text'),
        ('你好', None, 'zhipu_speech_voice'), ('你好', '音色', 'zhipu_speech_voice'),
    ]:
        await check_invalid_input_never_reaches_the_provider(text, voice, code)


async def check_invalid_input_never_reaches_the_provider(text, voice, code):
    adapter = ZhipuSpeech(httpx.MockTransport(lambda _: pytest.fail('invalid input reached provider')))
    with pytest.raises(ProjectError) as error:
        await adapter.speech(config(), SpeechRequest(text, voice))
    assert error.value.code == code


@pytest.mark.cpu
def test_list_offers_documented_presets_and_private_clones_only():
    value = config()
    def handle(request):
        assert request.method == 'GET' and request.url.path == '/api/paas/v4/voice/list'
        assert request.url.params['voiceType'] == 'PRIVATE'
        return listing((CLONED, '旁白 测试/一'))
    result = library(value, handle).list(value['id'])
    voices = {voice['voiceId']: voice for voice in result['voices']}
    assert list(voices)[:len(ZHIPU_PRESET_VOICES)] == list(ZHIPU_PRESET_VOICES)
    assert all(voices[name]['source'] == 'builtin' and not voices[name]['canDelete'] for name in ZHIPU_PRESET_VOICES)
    clone = voices[CLONED]
    assert clone['name'] == '旁白 测试/一' and clone['source'] == 'uploaded' and clone['canDelete'] and clone['compatible']
    assert clone['previewUrl'].startswith('/api/voices/' + CLONED + '/preview?')
    assert result['nextCursor'] is None


@pytest.mark.cpu
def test_unexpected_listing_is_rejected():
    for body in [{'voice_list': [{'voice': 'x', 'voice_type': 'OFFICIAL'}]}, {'voice_list': None}, {}]:
        check_unexpected_listing_is_rejected(body)


def check_unexpected_listing_is_rejected(body):
    value = config()
    with pytest.raises(ProjectError) as error:
        library(value, lambda _: httpx.Response(200, json=body)).list(value['id'])
    assert error.value.code == 'voice_provider_protocol'


@pytest.mark.cpu
def test_create_uploads_clones_cleans_up_and_reads_back():
    value = config()
    calls = []
    def handle(request):
        calls.append((request.method, request.url.path))
        if request.url.path.endswith('/files') and request.method == 'POST':
            body = request.read()
            assert b'name="purpose"\r\n\r\nvoice-clone-input' in body and b'RIFF' in body
            return httpx.Response(200, json={'id': 'in-1.wav', 'object': 'file', 'purpose': 'voice-clone-input'})
        if request.url.path.endswith('/voice/clone'):
            payload = json.loads(request.content)
            assert payload['model'] == 'glm-tts-clone' and payload['voice_name'] == 'Alice'
            assert payload['file_id'] == 'in-1.wav' and payload['input'].strip() and payload['text'] == '你好'
            return httpx.Response(200, json={'voice': CLONED, 'file_id': 'out-1.wav', 'file_purpose': 'voice-clone-output'})
        if request.method == 'DELETE':
            assert request.url.path.endswith('/files/in-1.wav')
            return httpx.Response(200, json={'id': 'in-1.wav', 'deleted': True})
        return listing((CLONED, 'Alice'))
    record = library(value, handle).create(value['id'], wav(), filename='sample.wav', name='Alice', ref_text='你好')
    assert record['voiceId'] == CLONED and record['source'] == 'uploaded' and record['previewUrl']
    assert calls[:3] == [('POST', '/api/paas/v4/files'), ('POST', '/api/paas/v4/voice/clone'),
                         ('DELETE', '/api/paas/v4/files/in-1.wav')]


@pytest.mark.cpu
def test_failed_clone_still_deletes_the_uploaded_sample():
    for message, code, status in [
        ('音色名称已存在', 'voice_name_taken', 409),
        ('API 调用参数有误，请检查文档。no audio segment found', 'voice_provider_error', 400),
    ]:
        check_failed_clone_still_deletes_the_uploaded_sample(message, code, status)


def check_failed_clone_still_deletes_the_uploaded_sample(message, code, status):
    value = config()
    deleted = []
    def handle(request):
        if request.url.path.endswith('/files') and request.method == 'POST':
            return httpx.Response(200, json={'id': 'in-2.wav'})
        if request.method == 'DELETE':
            deleted.append(request.url.path)
            return httpx.Response(200, json={'deleted': True})
        return httpx.Response(400, json={'error': {'code': '1214' if '名称' in message else '1210', 'message': message}})
    with pytest.raises(ProjectError) as error:
        library(value, handle).create(value['id'], wav(), filename='sample.wav', name='Alice')
    assert error.value.code == code and error.value.status == status
    assert deleted == ['/api/paas/v4/files/in-2.wav']


@pytest.mark.cpu
def test_cleanup_failure_is_logged_and_never_hides_the_created_voice(caplog):
    # A sample the provider refuses to delete must not fail the clone, but it
    # must leave a trace: the file stays in the account until its owner acts.
    value = config()
    def handle(request):
        if request.url.path.endswith('/files') and request.method == 'POST':
            return httpx.Response(200, json={'id': 'in-3.wav'})
        if request.method == 'DELETE':
            return httpx.Response(500, json={'error': {'code': '1234', 'message': '内部错误'}})
        if request.url.path.endswith('/voice/clone'):
            return httpx.Response(200, json={'voice': CLONED})
        return listing((CLONED, 'Alice'))
    with caplog.at_level('WARNING', logger='opendirector.application.library.voice_library'):
        record = library(value, handle).create(value['id'], wav(), filename='sample.wav', name='Alice')
    assert record['voiceId'] == CLONED and record['source'] == 'uploaded'
    warnings = [r for r in caplog.records if r.levelname == 'WARNING']
    assert len(warnings) == 1, caplog.text
    assert '语音样本清理未完成' in warnings[0].getMessage()
    # The operator needs the provider's own classification to act on it.
    assert 'voice_provider_error' in warnings[0].getMessage()
    assert warnings[0].exc_info is not None, 'the cause must stay attached for diagnosis'
    assert value['apiKey'] not in caplog.text


# Name the cases explicitly: a generated id would carry the whole sample into
# PYTEST_CURRENT_TEST, and an id past MAX_ARG_STRLEN breaks every ffprobe call.
@pytest.mark.cpu
def test_invalid_recording_never_reaches_the_provider():
    for data, filename, code in [
        (wav(1), 'sample.wav', 'voice_duration'), (wav(31), 'sample.wav', 'voice_duration'),
        (wav(), 'sample.m4a', 'voice_format'), (b'not audio', 'sample.wav', 'voice_audio_invalid'),
    ]:
        check_invalid_recording_never_reaches_the_provider(data, filename, code)


def check_invalid_recording_never_reaches_the_provider(data, filename, code):
    value = config()
    service = library(value, lambda _: pytest.fail('invalid upload reached provider'))
    with pytest.raises(ProjectError) as error:
        service.create(value['id'], data, filename=filename, name='Alice')
    assert error.value.code == code


@pytest.mark.cpu
def test_quota_during_registry_calls_is_reported_as_quota():
    check_quota_during_registry_calls_is_reported_as_quota()
    check_delete_posts_the_voice_and_rejects_presets_and_unknown_voices()
    check_delete_error_in_success_envelope_is_not_reported_as_deleted()


def check_quota_during_registry_calls_is_reported_as_quota():
    value = config()
    reply = httpx.Response(429, json={'error': {'code': '1113', 'message': '余额不足或无可用资源包,请充值。'}})
    with pytest.raises(ProjectError) as error:
        library(value, lambda _: reply).list(value['id'])
    assert error.value.code == 'voice_provider_quota'


def check_delete_posts_the_voice_and_rejects_presets_and_unknown_voices():
    value = config()
    scope = input_rules(value)['voiceLibrary']['connectionId']
    posted = []
    def handle(request):
        if request.url.path.endswith('/voice/delete'):
            posted.append(json.loads(request.content))
            return httpx.Response(200, json={'voice': CLONED, 'update_time': '2026-11-10 10:05:57'})
        return listing((CLONED, 'Alice'))
    service = library(value, handle)
    service.delete(value['id'], CLONED, scope)
    assert posted == [{'voice': CLONED}]
    for voice, code in [('tongtong', 'voice_delete_unsupported'), ('missing', 'voice_not_found')]:
        with pytest.raises(ProjectError) as error: service.delete(value['id'], voice, scope)
        assert error.value.code == code
    with pytest.raises(ProjectError) as error: service.delete(value['id'], CLONED, 'other')
    assert error.value.code == 'voice_connection_changed'
    assert len(posted) == 1


def check_delete_error_in_success_envelope_is_not_reported_as_deleted():
    value = config()
    scope = input_rules(value)['voiceLibrary']['connectionId']
    def handle(request):
        if request.url.path.endswith('/voice/delete'):
            return httpx.Response(200, json={'error': {'code': '500', 'message': 'not supported'}})
        return listing((CLONED, 'Alice'))
    with pytest.raises(ProjectError) as error:
        library(value, handle).delete(value['id'], CLONED, scope)
    assert error.value.code == 'voice_provider_error'


@pytest.mark.cpu
def test_preview_downloads_cdn_wave_without_credentials():
    check_preview_downloads_cdn_wave_without_credentials()
    check_preview_rejects_non_wave_and_private_destinations()


def check_preview_downloads_cdn_wave_without_credentials():
    value = config()
    scope = input_rules(value)['voiceLibrary']['connectionId']
    def handle(request):
        if request.url.host == 'open.bigmodel.cn':
            return listing((CLONED, 'Alice'))
        assert 'authorization' not in request.headers
        return httpx.Response(200, content=wav(.2), headers={'content-type': 'application/octet-stream'})
    data, mime = library(value, handle).preview(value['id'], CLONED, scope)
    assert mime == 'audio/wav' and data[:4] == b'RIFF'


def check_preview_rejects_non_wave_and_private_destinations():
    value = config()
    scope = input_rules(value)['voiceLibrary']['connectionId']
    def handle(request):
        if request.url.host == 'open.bigmodel.cn':
            return listing((CLONED, 'Alice'))
        return httpx.Response(200, content=b'<html>', headers={'content-type': 'application/octet-stream'})
    with pytest.raises(ProjectError) as error:
        library(value, handle).preview(value['id'], CLONED, scope)
    assert error.value.code == 'voice_provider_error'
    def private(request):
        if request.url.host == 'open.bigmodel.cn':
            return httpx.Response(200, json={'voice_list': [{'voice': CLONED, 'voice_name': 'A', 'voice_type': 'PRIVATE',
                                                             'download_url': 'https://127.0.0.1/x.wav'}]})
        pytest.fail('private preview destination was contacted')
    from opendirector.application.library.voice_library import _public_https
    with pytest.raises(ProjectError) as error:
        library(value, private, resolve_public=_public_https).preview(value['id'], CLONED, scope)
    assert error.value.code == 'voice_provider_error'


@pytest.mark.cpu
def test_generation_snapshot_and_preflight(tmp_path):
    from generation_helpers import command, new_project
    from opendirector.application.creation.creation_generation import CreationGeneration
    from opendirector.infrastructure.model_configs import ModelConfigs
    project = new_project(tmp_path)
    configs = ModelConfigs(tmp_path)
    saved = configs.save('audio', BASE, 'glm-tts', SECRET, protocol='openai')
    assert saved['inputRules']['profile'] == 'zhipu-speech'
    runner = CreationGeneration(project[0], configs)
    runner.voices = library(configs.resolve(saved['id'], 'audio'), lambda _: listing((CLONED, 'Alice')))
    scope = saved['inputRules']['voiceLibrary']['connectionId']
    deleted = dict(connectionId=scope, voiceId='missing', name='Gone', source='uploaded', hasReferenceAudio=True)
    for parameters, code in [({'voice': None}, 'zhipu_speech_voice'),
                             ({'voice': 'missing', 'voiceSelection': deleted}, 'voice_not_found'),
                             ({'voice': CLONED, 'voiceSelection': {**deleted, 'voiceId': CLONED, 'connectionId': 'stale'}}, 'voice_connection_changed')]:
        request = command(project, saved, prompt='Read this', parameters=parameters)
        receipt = runner.prepare(request, session=project[2])
        assert receipt.status == 'rejected' and receipt.issues[0].code == code, receipt
    assert project[0].snapshot(project[1]).jobs == ()
    selection = {**deleted, 'voiceId': CLONED, 'name': 'Alice'}
    request = command(project, saved, prompt='Read this', parameters={'voice': CLONED, 'voiceSelection': selection})
    receipt = runner.prepare(request, session=project[2])
    assert receipt.status != 'rejected', receipt
    job = project[0].snapshot(project[1]).jobs[-1]
    execution = job.execution.model_dump() if hasattr(job.execution, 'model_dump') else job.execution
    assert execution['voice'] == CLONED and execution['format'] == 'wav'

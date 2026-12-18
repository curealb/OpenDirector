import asyncio
import io
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from PIL import Image

from generation_helpers import command, new_project, prepared, settled
from opendirector.agent.tools import AgentTools
from opendirector.application.providers.local_engines import LocalEngines, MossEngine
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.local_h3.client import ComfyUIClient
from opendirector.local_h3.moss import MODEL_ID, RECIPE_ID

pytestmark = pytest.mark.cpu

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


@pytest.mark.parametrize('profile', ['bf16', 'int8', 'int8-lowvram'])
@pytest.mark.parametrize('source', ['ui', 'agent'])
@pytest.mark.parametrize(('accelerated', 'resume'), [(False, False), (True, False), (True, True)])
def test_comfy_moss_saves_prompt_identity_and_png_to_project(tmp_path, accelerated, resume, source, profile):
    project = new_project(tmp_path)
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = save(configs, accelerated, profile=profile)
    assert config['inputRules']['allowedKinds'] == ['text']
    assert config['inputRules']['maxImages'] == 0
    manager = CreationGeneration(store, configs)
    host = SimpleNamespace(device={'platform': 'Windows', 'arch': 'AMD64'}, configs=configs, busy=lambda _: False)
    manager.local_engines = LocalEngines(MossEngine(manager.provider.comfy_moss.manager, host))
    requests = []
    graphs = []

    def handle(request):
        requests.append(request.url.path)
        if request.url.path == '/prompt':
            graphs.append(json.loads(request.content)['prompt'])
            return httpx.Response(200, json={'prompt_id': 'job-1'})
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
    expected = ['/prompt', '/history/job-1', '/history/job-1', '/view']
    if resume:
        expected.extend(['/history/job-1', '/view'])
    assert requests == expected
    graph, = graphs
    assert job.adapterParameters['memoryProfile'] == profile
    assert ('bf16' if profile == 'bf16' else 'int8') in graph['20']['inputs']['unet_name']
    assert ('21' in graph) == accelerated
    assert graph['32']['inputs']['noise_seed'] == job.adapterParameters['seed']
    assert graph['30']['inputs']['text'] == 'night sky'
    assert ('imageAdapterId' in job.adapterParameters) == accelerated
    assert graph['34']['class_type'] == ('ManualSigmas' if accelerated else 'BasicScheduler')


@pytest.mark.parametrize('capabilities', [None, ['t2i', 'int4'], ['t2i', 'int8', 'int8-lowvram']])
def test_moss_rejects_unmanaged_and_invalid_profiles(tmp_path, capabilities):
    store, _, _ = new_project(tmp_path)
    configs = ModelConfigs(store.local.repository)
    with pytest.raises(ProjectError):
        configs.save('image', URL, MODEL_ID, '', protocol='comfyui', connection_type='self_hosted',
                     local_capabilities=capabilities)


@pytest.mark.parametrize(('accelerated', 'profile'), [(False, 'int8'), (True, 'int8-lowvram')])
def test_moss_rejects_image_inputs_and_interrupts_changed_mode(tmp_path, accelerated, profile):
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

import asyncio
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from contextlib import contextmanager
from dataclasses import replace
import json
import runpy
import subprocess
import sys
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from opendirector import local_hardware
from opendirector.application.library.voice_library import VoiceLibrary
from opendirector.application.providers.local_engines import LocalAction
from opendirector.domain.providers.local_catalog import Recipe, model_library
from opendirector.domain.providers.local_models import ModelRecipe, load_catalog
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import local_model_worker
from opendirector.infrastructure.cuda_inference import CUDA_PROJECT, MODEL, CudaInferenceBackend, MetalInferenceBackend
from opendirector.infrastructure.local_inference import LocalInferenceBackend, Progress
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.integrations.providers import GenerationProviders
from opendirector.local_h3 import catalog, supervisor
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.installer import Installer
from opendirector.local_h3.manager import LocalH3Manager
from opendirector_api.main import create_app


pytestmark = pytest.mark.cpu


class FakeProcess:
    def __init__(self):
        self.alive = True
        self.image_adapter = None
        self.url = 'http://127.0.0.1:19231'
        self.token = 'private-inference-key'
        self.hold_stop = threading.Event()
        self.hold_stop.set()
        self.stopping = threading.Event()
        self.stop_calls = 0

    async def stop(self):
        self.stop_calls += 1
        self.stopping.set()
        while not self.hold_stop.is_set():
            await asyncio.sleep(.01)
        self.alive = False


class FakeBackend(MetalInferenceBackend):
    def __init__(self, repository):
        super().__init__(repository)
        self.installs = 0
        self.downloads = []
        self.adapter_downloads = []
        self.cache = repository / 'hub'
        self.launched = []
        self.max_alive = {}
        self.hold_download = threading.Event()
        self.hold_download.set()
        self.download_holds = {}
        self.hold_prepare = threading.Event()
        self.hold_prepare.set()
        self.prepare_calls = 0
        self.preparing = 0
        self.max_preparing = 0
        self.fail_ready = False
        self.hold_ready = threading.Event()
        self.hold_ready.set()

    def device(self):
        return {'supported': True, 'platform': 'Darwin', 'arch': 'arm64', 'memoryBytes': 16 * 1024 ** 3, **self.disk_space()}

    def disk_space(self):
        return {'runtimeFreeBytes': 80 * 1024 ** 3, 'weightsFreeBytes': 40 * 1024 ** 3}

    def runtime_intact(self):
        return (self.root / 'fake-runtime.json').exists()

    def weights_available(self, recipe):
        return not recipe.get('requiredFiles') or super().weights_available(recipe)

    async def prepare(self, spec, *, on_progress=lambda value: None):
        self.prepare_calls += 1
        self.preparing += 1
        self.max_preparing = max(self.max_preparing, self.preparing)
        on_progress({'phase': 'checking_environment'})
        while not self.hold_prepare.is_set():
            await asyncio.sleep(.01)
        marker = self.root / 'fake-runtime.json'
        if not marker.exists():
            self.installs += 1
            marker.write_text(json.dumps(spec))
        assert json.loads(marker.read_text()) == spec
        self.preparing -= 1

    async def download(self, recipe, revision, progress):
        self.downloads.append((recipe['id'], revision))
        progress({'phase': 'downloading_weights', 'revision': recipe['revision'], 'artifact': recipe['modelId'],
                  'totalBytes': recipe['downloadBytes'], 'completedBytes': (recipe['downloadBytes'] + 3) // 4,
                  'bytesPerSecond': 2 * 1024 ** 2, 'sampledAt': round(time.time() * 1000)})
        held = self.download_holds.get(recipe['id'], self.hold_download)
        while not held.is_set():
            await asyncio.sleep(.01)
        return str(self.snapshot_directory(recipe)), recipe['revision']

    async def download_adapter(self, recipe: ModelRecipe, on_progress: Progress, *, log_id: str | None = None) -> None:
        self.adapter_downloads.append(recipe['id'])

    async def launch(self, recipe, snapshot):
        process = FakeProcess()
        self.launched.append((recipe['id'], process))
        alive = sum(item.alive for recipe_id, item in self.launched if recipe_id == recipe['id'])
        self.max_alive[recipe['id']] = max(self.max_alive.get(recipe['id'], 0), alive)
        return process

    async def ready(self, process, recipe, *, on_progress=lambda value: None):
        on_progress({'phase': 'waiting_service'})
        while not self.hold_ready.is_set():
            await asyncio.sleep(.01)
        if self.fail_ready:
            raise RuntimeError('Fixture startup failure')

    async def start_gateway(self, acquire):
        if not self.gateway_url:
            self.gateway_url = f'http://127.0.0.1:{21000 + len(self.launched)}'
        return self.gateway_url


@contextmanager
def application(path, backend=None):
    backend = backend or FakeBackend(path)
    app = create_app(LocalProjects(path), local_inference_backend=backend)
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}
    with TestClient(app, headers=headers) as client:
        yield client, app.state.local_models, backend


def wait_state(client, deployment_id, state):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        values = client.get('/api/local-models').json()['deployments']
        value = next(item for item in values if item['id'] == deployment_id)
        if value['state'] == state:
            return value
        time.sleep(.01)
    pytest.fail(f'Deployment did not reach {state}: {value}')


def deploy(client, recipe='moss-image-base'):
    response = client.post('/api/local-models', json={'recipeId': recipe})
    assert response.status_code == 202, response.text
    value = response.json()
    return wait_state(client, value['id'], 'ready')


@pytest.fixture(params=['moss-image-base', 'moss-image-sft'])
def moss_recipe(request: pytest.FixtureRequest) -> ModelRecipe:
    return next(recipe for recipe in load_catalog()['models'] if recipe['id'] == request.param)


def test_moss_profile_comes_from_running_service_only(tmp_path, moss_recipe):
    with application(tmp_path) as (client, service, _):
        record = deploy(client, moss_recipe['id'])
        process = service.processes[record['id']]
        process.image_adapter = moss_recipe['optionalAdapter']
        config_id = record['configId']
        assert service.configs.resolve(config_id, 'image', require_running=True)['imageAdapter']
        assert 'imageAdapter' not in service.configs.resolve(config_id, 'image')
        assert 'imageAdapter' not in client.get('/api/model-configs').json()[0]
        process.image_adapter = None
        assert 'imageAdapter' not in service.configs.resolve(config_id, 'image', require_running=True)


@pytest.mark.parametrize('voice', [None, 'narrator'])
@pytest.mark.parametrize('recipe', ['breeze-tts-2', 'breeze-tts-2-cuda'])
def test_breeze_deployment_sends_voice_without_inline_reference(tmp_path, voice, recipe):
    backend = FakeBackend(tmp_path)
    if recipe == 'breeze-tts-2-cuda':
        backend.catalog = CudaInferenceBackend.catalog
    with application(tmp_path, backend) as (client, service, _):
        deployment = deploy(client, recipe)
        config = service.configs.resolve(deployment['configId'], 'audio', require_running=True)
        rules = client.get('/api/model-configs').json()[0]['inputRules']['voiceLibrary']
        assert rules['requiresTranscript'] and rules['supportsUploadedVoices']
        assert not rules['requiresReferenceAudio']
        library = VoiceLibrary(service.configs, httpx.MockTransport(lambda request: httpx.Response(200, json={'voices': []})))
        assert library.list(config['id'])['capabilities'] == rules
        library.validate_selection(config, 'default', None)
        library.validate_selection(config, None, None)
        assert config['modelId'] == 'BreezeBlue/Breeze-TTS-2'
        assert config['protocol'] == 'openai'

        def speech(request):
            assert request.url.path.endswith('/v1/audio/speech')
            assert json.loads(request.content) == {
                'model': config['modelId'], 'input': '你好', 'voice': voice or 'default', 'response_format': 'mp3'}
            return httpx.Response(200, content=b'audio')

        provider = GenerationProviders(LocalProjects(tmp_path), httpx.MockTransport(speech))
        task = {'kind': 'audio', 'projectId': 'owner', 'prompt': '你好', 'referenceIds': [], 'parameters': {}}
        if voice:
            task['parameters']['voice'] = voice
        assert asyncio.run(provider.generate(config, task, AsyncMock())) == ('mp3', b'audio')


def test_breeze_launch_uses_packaged_mps_profile(tmp_path, monkeypatch):
    recipe = next(item for item in load_catalog()['models'] if item['id'] == 'breeze-tts-2')
    snapshot = tmp_path / 'hub' / 'models--BreezeBlue--Breeze-TTS-2' / 'snapshots' / recipe['revision']
    snapshot.mkdir(parents=True)
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    launcher = LocalInferenceBackend(tmp_path / 'launcher')
    launcher.python = Path(sys.executable)

    async def create(*args, env, **kwargs):
        assert env['TORCHDYNAMO_DISABLE'] == '1'
        assert env['PYTORCH_ENABLE_MPS_FALLBACK'] == '0'
        assert args[args.index('--served-model-name') + 1] == recipe['modelId']
        entry = Path(args[args.index(str(snapshot)) - 2])
        assert entry.parts[-2:] == ('local_breeze', 'serve.py')
        assert entry.is_file()
        profile = Path(args[args.index('--deploy-config') + 1])
        assert 'model_runner: v2' in profile.read_text()
        stdout = asyncio.StreamReader()
        stdout.feed_data(b'{"childPid":12345}\n')
        return SimpleNamespace(stdout=stdout, returncode=None)

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', create)
    launcher.open()
    try:
        process = asyncio.run(launcher.launch(recipe, snapshot))
        process.log.close()
    finally:
        asyncio.run(launcher.close())


def test_breeze_service_resolves_the_recording_and_transcript_before_synthesis(monkeypatch):
    class Adapter:
        name = 'breeze_tts_2'

        def validate(self, request):
            if request.ref_audio and not request.ref_text:
                return 'missing transcript'

    def resolve(request):
        if request.voice == 'missing':
            return 'missing audio'
        if request.voice == 'untranscribed':
            request.ref_audio = 'data:audio/wav;base64,UklGRg=='
        if request.voice == 'alice':
            request.ref_audio = 'data:audio/wav;base64,UklGRg=='
            request.ref_text = '你好'

    registry = {}
    for module, values in {
        'vllm_omni.entrypoints.cli.main': dict(main=lambda: None),
        'vllm_omni.entrypoints.openai.tts_adapters': dict(TTS_ADAPTER_REGISTRY=registry),
        'vllm_omni.entrypoints.openai.tts_adapters.breeze_tts_2': dict(BreezeTTS2Adapter=Adapter),
    }.items():
        monkeypatch.setitem(sys.modules, module, SimpleNamespace(**values))
    from opendirector.infrastructure.local_inference import WORKER
    runpy.run_path(str(WORKER.parent / 'local_breeze' / 'serve.py'), run_name='__main__')
    adapter = registry['breeze_tts_2']()
    adapter.ctx = SimpleNamespace(server=SimpleNamespace(_apply_uploaded_speaker=resolve))
    request = SimpleNamespace(voice='alice', ref_audio=None, ref_text=None)
    assert adapter.validate(request) is None
    assert (request.voice, request.ref_audio, request.ref_text) == ('default', 'data:audio/wav;base64,UklGRg==', '你好')
    assert adapter.validate(request) is None
    assert adapter.validate(SimpleNamespace(voice='alice', ref_audio=None, ref_text='override'))
    for voice in ('unknown', 'missing', 'untranscribed'):
        assert adapter.validate(SimpleNamespace(voice=voice, ref_audio=None, ref_text=None))
    default = SimpleNamespace(voice='default', ref_audio=None, ref_text=None)
    assert adapter.validate(default) is None and default.ref_audio is None


@pytest.mark.parametrize('missing', [False, True])
def test_invalid_moss_adapter_blocks_launch(tmp_path, monkeypatch, moss_recipe, missing):
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'cache'))
    backend = LocalInferenceBackend(tmp_path)
    recipe = moss_recipe
    path = backend.root / 'adapters' / recipe['id'] / recipe['optionalAdapter']['file']
    path.parent.mkdir(parents=True)
    if missing:
        recipe['accelerated'] = True
    else:
        path.write_bytes(b'truncated')
    snapshot = backend.cache / ('models--' + recipe['modelId'].replace('/', '--')) / 'snapshots' / recipe['revision']
    snapshot.mkdir(parents=True)
    backend.open()
    try:
        with pytest.raises(ProjectError) as error:
            asyncio.run(backend.launch(recipe, snapshot))
        assert error.value.code == 'local_model_start'
    finally:
        asyncio.run(backend.close())


@pytest.mark.parametrize('enabled, choice', [(True, None), (True, False), (True, True), (False, None)])
def test_moss_launcher_uses_matching_adapter(tmp_path, monkeypatch, moss_recipe, enabled, choice):
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'cache'))
    backend = LocalInferenceBackend(tmp_path)
    recipe = moss_recipe
    if recipe['id'] == 'moss-image-base':
        filename = 'moss_base_4step_rank_64_lora.safetensors'
        digest = 'db014c27ca4fe0d63c7bed56d3dcd69a91bae07d83aeb34f5286483272502fe4'
        adapter_id = 'lvladikov-base-4step-r64'
    else:
        filename = 'moss_sft_4step_rank_64_lora.safetensors'
        digest = 'ee75c67bccdb11343e419b8434e904dbcaec8e7f443b3b722cc4924a69424767'
        adapter_id = 'lvladikov-4step-r64'
    path = backend.root / 'adapters' / recipe['id'] / filename
    if enabled:
        path.parent.mkdir(parents=True)
        with path.open('wb') as file:
            file.truncate(594633632)
    snapshot = backend.cache / ('models--' + recipe['modelId'].replace('/', '--')) / 'snapshots' / recipe['revision']
    snapshot.mkdir(parents=True)
    if choice is not None:
        recipe = {**recipe, 'accelerated': choice}
    distilled = enabled and choice is not False

    async def create(*args, env, **kwargs):
        assert str(path) not in env.values() and digest not in env.values()
        entry = args[args.index('serve') + 4:args.index(str(snapshot))]
        if distilled:
            assert Path(entry[0]).parts[-2:] == ('local_moss_image', 'serve.py')
            assert entry[1:] == (str(path), digest, 'serve')
        else:
            assert entry == ('-m', 'vllm_omni.entrypoints.cli.main', 'serve')
        stdout = asyncio.StreamReader()
        stdout.feed_data(b'{"childPid":12345}\n')
        return SimpleNamespace(stdout=stdout, returncode=None)

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', create)
    backend.open()
    try:
        process = asyncio.run(backend.launch(recipe, snapshot))
        process.log.close()
        if distilled:
            assert process.image_adapter == {'id': adapter_id, 'sampling': {
                'num_inference_steps': 4, 'guidance_scale': 1.0, 'flow_shift': 5.0}}
        else:
            assert process.image_adapter is None
    finally:
        asyncio.run(backend.close())


def test_status_refreshes_runtime_and_weight_disk_space_independently(tmp_path, monkeypatch):
    with application(tmp_path) as (client, service, backend):
        first = client.get('/api/local-models').json()['device']
        assert first['runtimeFreeBytes'] == 80 * 1024 ** 3
        assert first['weightsFreeBytes'] == 40 * 1024 ** 3
        monkeypatch.setattr(backend, 'disk_space', lambda: {
            'runtimeFreeBytes': 12 * 1024 ** 3, 'weightsFreeBytes': 1024 ** 3})
        latest = client.get('/api/local-models').json()['device']
        assert latest['runtimeFreeBytes'] == 12 * 1024 ** 3
        assert latest['weightsFreeBytes'] == 1024 ** 3
        assert 'freeBytes' not in latest


def test_models_share_one_environment_and_register_only_after_readiness(tmp_path):
    with application(tmp_path) as (client, service, backend):
        first = deploy(client)
        models = client.get('/api/model-configs').json()
        assert len(models) == 1 and models[0]['localDeployment']['state'] == 'ready'
        assert models[0]['inputRules']['imageOutputs'][0]['size'] == '512x512'
        assert models[0]['inputRules']['maxImages'] == 0
        assert 'apiKey' not in models[0]
        second = deploy(client, 'moss-tts-nano')
        assert backend.installs == 1
        assert backend.launched[0][1].alive
        assert service.record(first['id'])['state'] == 'ready'
        assert service.record(second['id'])['state'] == 'ready'
        assert service.configs.resolve(first['configId'], 'image', require_running=True)['id'] == first['configId']
        assert backend.prepare_calls == 1
        assert len(service.configs.list()) == 2
    assert all(not process.alive for _, process in backend.launched)


def test_repeated_deploy_is_idempotent_cancel_preserves_revision_and_retry_resumes(tmp_path):
    backend = FakeBackend(tmp_path)
    backend.hold_download.clear()
    with application(tmp_path, backend) as (client, service, _):
        first = client.post('/api/local-models', json={'recipeId': 'moss-image-base'}).json()
        wait_state(client, first['id'], 'downloading')
        again = client.post('/api/local-models', json={'recipeId': 'moss-image-base'}).json()
        assert first['id'] == again['id']
        assert client.get('/api/model-configs').json() == []
        assert client.post(f"/api/local-models/{first['id']}/stop").status_code == 204
        wait_state(client, first['id'], 'stopped')
        pinned = service.record(first['id'])['revision']
        assert pinned == load_catalog()['models'][1]['revision']
        backend.hold_download.set()
        finished = deploy(client)
        assert finished['id'] == first['id'] and backend.downloads[-1][1] == pinned
        assert backend.installs == 1 and len(client.get('/api/model-configs').json()) == 1


def test_active_request_prevents_stopping_its_model_but_allows_other_models(tmp_path):
    with application(tmp_path) as (client, service, _):
        value = deploy(client)
        _, _, release = service.acquire(value['id'], 'Bearer ' + service.token)
        try:
            for path, method, body in [
                (f"/api/local-models/{value['id']}/stop", 'POST', None),
                (f"/api/local-models/{value['id']}", 'DELETE', None),
            ]:
                response = client.request(method, path, json=body)
                assert response.status_code == 409 and response.json()['code'] == 'local_model_busy'
            other = deploy(client, 'moss-tts-nano')
            assert service.record(value['id'])['state'] == 'ready'
            assert service.record(other['id'])['state'] == 'ready'
        finally:
            release()
            release()
        assert client.post(f"/api/local-models/{value['id']}/stop").status_code == 204
        assert service.requests[value['id']] == 0
        assert service.record(other['id'])['state'] == 'ready'


def test_invalid_credentials_and_a_stopped_model_have_different_errors(tmp_path):
    with application(tmp_path) as (client, service, _):
        value = deploy(client)
        for authorization in ['', 'Bearer invalid']:
            with pytest.raises(ProjectError) as caught:
                service.acquire(value['id'], authorization)
            assert caught.value.status == 403 and caught.value.code == 'local_model_auth'
        assert service.record(value['id'])['state'] == 'ready'
        assert client.post(f"/api/local-models/{value['id']}/stop").status_code == 204
        with pytest.raises(ProjectError) as caught:
            service.acquire(value['id'], 'Bearer ' + service.token)
        assert caught.value.status == 503 and caught.value.code == 'local_model_stopped'


def test_download_does_not_block_another_model_and_stop_is_independent(tmp_path):
    backend = FakeBackend(tmp_path)
    backend.download_holds['moss-image-base'] = threading.Event()
    with application(tmp_path, backend) as (client, service, _):
        downloading = client.post('/api/local-models', json={'recipeId': 'moss-image-base'}).json()
        value = wait_state(client, downloading['id'], 'downloading')
        assert value['progress']['completedBytes'] > 0 and value['progress']['bytesPerSecond'] > 0
        other = deploy(client, 'moss-tts-nano')
        assert service.record(downloading['id'])['state'] == 'downloading'
        assert service.record(other['id'])['state'] == 'ready'
        assert backend.prepare_calls == 1
        assert client.post(f"/api/local-models/{downloading['id']}/stop").status_code == 204
        assert service.record(other['id'])['state'] == 'ready'
        assert backend.launched[0][1].alive


@pytest.mark.parametrize('by_recipe', [False, True])
def test_start_waits_for_the_same_deployment_to_finish_stopping(tmp_path, by_recipe):
    with application(tmp_path) as (client, service, backend):
        value = deploy(client)
        original = backend.launched[0][1]
        original.hold_stop.clear()
        with ThreadPoolExecutor(max_workers=2) as pool:
            stopping = pool.submit(client.post, f"/api/local-models/{value['id']}/stop")
            try:
                assert original.stopping.wait(3)
                starting = (pool.submit(client.post, '/api/local-models', json={'recipeId': 'moss-image-base'})
                            if by_recipe else pool.submit(client.post, f"/api/local-models/{value['id']}/start"))
                with pytest.raises(FutureTimeoutError):
                    starting.result(timeout=.1)
                assert service.record(value['id'])['state'] == 'stopping'
                assert len(backend.launched) == 1
            finally:
                original.hold_stop.set()
            assert stopping.result(timeout=3).status_code == 204
            response = starting.result(timeout=3)
            assert response.status_code == 202 and response.json()['id'] == value['id']
        wait_state(client, value['id'], 'ready')
        assert original.stop_calls == 1 and not original.alive
        assert backend.max_alive['moss-image-base'] == 1
        assert service.processes[value['id']] is backend.launched[-1][1]
        _, _, release = service.acquire(value['id'], 'Bearer ' + service.token)
        release()


@pytest.mark.parametrize('by_recipe', [False, True])
def test_start_waits_for_removal_and_rechecks_deployment_identity(tmp_path, by_recipe):
    with application(tmp_path) as (client, service, backend):
        value = deploy(client)
        original = backend.launched[0][1]
        original.hold_stop.clear()
        with ThreadPoolExecutor(max_workers=2) as pool:
            removing = pool.submit(client.delete, f"/api/local-models/{value['id']}")
            try:
                assert original.stopping.wait(3)
                starting = (pool.submit(client.post, '/api/local-models', json={'recipeId': 'moss-image-base'})
                            if by_recipe else pool.submit(client.post, f"/api/local-models/{value['id']}/start"))
                with pytest.raises(FutureTimeoutError):
                    starting.result(timeout=.1)
                assert len(backend.launched) == 1
            finally:
                original.hold_stop.set()
            assert removing.result(timeout=3).status_code == 204
            response = starting.result(timeout=3)
        assert value['id'] not in service.records and value['id'] not in service.processes
        assert all(item['id'] != value['configId'] for item in service.configs.list())
        if by_recipe:
            assert response.status_code == 202 and response.json()['id'] != value['id']
            wait_state(client, response.json()['id'], 'ready')
        else:
            assert response.status_code == 404 and len(backend.launched) == 1
        assert backend.max_alive['moss-image-base'] == 1
    assert all(not process.alive for _, process in backend.launched)


def test_repeated_stop_cannot_publish_stopped_before_the_process_exits(tmp_path):
    with application(tmp_path) as (client, service, backend):
        value = deploy(client)
        original = backend.launched[0][1]
        original.hold_stop.clear()
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(client.post, f"/api/local-models/{value['id']}/stop")
            try:
                assert original.stopping.wait(3)
                second = pool.submit(client.post, f"/api/local-models/{value['id']}/stop")
                with pytest.raises(FutureTimeoutError):
                    second.result(timeout=.1)
                assert service.record(value['id'])['state'] == 'stopping'
                assert original.stop_calls == 1
            finally:
                original.hold_stop.set()
            assert first.result(timeout=3).status_code == second.result(timeout=3).status_code == 204
        assert original.stop_calls == 1 and service.record(value['id'])['state'] == 'stopped'


def test_stopping_one_model_does_not_block_another_model(tmp_path):
    with application(tmp_path) as (client, service, backend):
        value = deploy(client)
        original = backend.launched[0][1]
        original.hold_stop.clear()
        with ThreadPoolExecutor(max_workers=1) as pool:
            stopping = pool.submit(client.post, f"/api/local-models/{value['id']}/stop")
            try:
                assert original.stopping.wait(3)
                other = deploy(client, 'moss-tts-nano')
                assert service.record(value['id'])['state'] == 'stopping'
                assert service.record(other['id'])['state'] == 'ready'
                assert service.processes[other['id']].alive
            finally:
                original.hold_stop.set()
            assert stopping.result(timeout=3).status_code == 204


def test_close_waits_for_a_process_already_stopping(tmp_path):
    with application(tmp_path) as (client, service, backend):
        value = deploy(client)
        original = backend.launched[0][1]
        original.hold_stop.clear()
        with ThreadPoolExecutor(max_workers=1) as pool:
            stopping = pool.submit(client.post, f"/api/local-models/{value['id']}/stop")
            try:
                assert original.stopping.wait(3)
                closing = client.portal.start_task_soon(service.close)
                with pytest.raises(FutureTimeoutError):
                    closing.result(timeout=.1)
                assert client.post('/api/local-models', json={'recipeId': 'moss-tts-nano'}).status_code == 409
            finally:
                original.hold_stop.set()
            assert stopping.result(timeout=3).status_code == 204
            closing.result(timeout=3)
        assert not original.alive and not service.processes


def test_cancelling_failure_cleanup_keeps_the_process_owned_until_it_exits(tmp_path):
    backend = FakeBackend(tmp_path)
    backend.fail_ready = True
    backend.hold_ready.clear()
    with application(tmp_path, backend) as (client, service, _):
        response = client.post('/api/local-models', json={'recipeId': 'moss-image-base'})
        value = wait_state(client, response.json()['id'], 'starting')
        original = backend.launched[0][1]
        original.hold_stop.clear()
        backend.hold_ready.set()
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                assert original.stopping.wait(3)
                stopping = pool.submit(client.post, f"/api/local-models/{value['id']}/stop")
                deadline = time.monotonic() + 3
                while original.stop_calls < 2 and time.monotonic() < deadline:
                    time.sleep(.01)
                assert original.stop_calls == 2
                assert service.processes[value['id']] is original and original.alive
                with pytest.raises(FutureTimeoutError):
                    stopping.result(timeout=.1)
            finally:
                original.hold_stop.set()
            assert stopping.result(timeout=3).status_code == 204
        assert service.record(value['id'])['state'] == 'stopped'
        assert not original.alive and value['id'] not in service.processes


def test_monitor_does_not_stop_a_replacement_from_an_old_process_snapshot(tmp_path):
    with application(tmp_path) as (client, service, backend):
        first = deploy(client)
        second = deploy(client, 'moss-tts-nano')
        original_first, original_second = (process for _, process in backend.launched)

        async def restart_monitor():
            service.monitor.cancel()
            await asyncio.gather(service.monitor, return_exceptions=True)
            original_first.alive = False
            original_first.hold_stop.clear()
            service.monitor = asyncio.create_task(service._monitor())

        client.portal.call(restart_monitor)
        try:
            assert original_first.stopping.wait(3)
            assert client.post(f"/api/local-models/{second['id']}/stop").status_code == 204
            assert client.post(f"/api/local-models/{second['id']}/start").status_code == 202
            wait_state(client, second['id'], 'ready')
        finally:
            original_first.hold_stop.set()
        wait_state(client, first['id'], 'failed')
        client.portal.call(asyncio.sleep, .1)
        assert service.record(second['id'])['state'] == 'ready'
        assert service.processes[second['id']].alive
        assert backend.launched[-1][1].stop_calls == 0 and original_second.stop_calls == 1


def test_concurrent_deployments_wait_for_one_shared_runtime_install(tmp_path):
    backend = FakeBackend(tmp_path)
    backend.hold_prepare.clear()
    with application(tmp_path, backend) as (client, service, _):
        first = client.post('/api/local-models', json={'recipeId': 'moss-image-base'}).json()
        second = client.post('/api/local-models', json={'recipeId': 'moss-tts-nano'}).json()
        assert first['id'] != second['id']
        deadline = time.monotonic() + 3
        while backend.prepare_calls == 0 and time.monotonic() < deadline:
            time.sleep(.01)
        assert backend.prepare_calls == 1 and backend.max_preparing == 1
        assert service.record(second['id'])['progress']['phase'] == 'waiting_runtime'
        backend.hold_prepare.set()
        wait_state(client, first['id'], 'ready')
        wait_state(client, second['id'], 'ready')
        assert backend.prepare_calls == 1 and backend.installs == 1


def test_restart_keeps_model_identity_rotates_credentials_and_never_trusts_old_running_state(tmp_path):
    with application(tmp_path) as (client, service, _):
        original = deploy(client)
        secret = service.configs.resolve(original['configId'], 'image')['apiKey']
    with application(tmp_path) as (client, service, backend):
        row = client.get('/api/model-configs').json()[0]
        assert row['id'] == original['configId'] and row['localDeployment']['state'] == 'stopped'
        assert service.configs.resolve(original['configId'], 'image')['apiKey'] != secret
        response = client.post(f"/api/local-models/{original['id']}/start")
        assert response.status_code == 202
        wait_state(client, original['id'], 'ready')
        assert backend.downloads == []
        assert len(client.get('/api/model-configs').json()) == 1
        assert service.configs.list()[0]['id'] == original['configId']


def test_failure_does_not_publish_model_and_retry_reuses_download(tmp_path):
    backend = FakeBackend(tmp_path)
    backend.fail_ready = True
    with application(tmp_path, backend) as (client, service, _):
        result = client.post('/api/local-models', json={'recipeId': 'moss-image-base'}).json()
        value = wait_state(client, result['id'], 'failed')
        assert value['errorCode'] == 'local_model_start' and value['installed']
        assert client.get('/api/model-configs').json() == []
        assert not backend.launched[0][1].alive
        backend.fail_ready = False
        deploy(client)
        assert len(backend.downloads) == 1
        assert 'private-inference-key' not in client.get('/api/local-models').text


@pytest.mark.parametrize('cancelled', [False, True])
def test_restart_does_not_register_an_unready_deployment(tmp_path, cancelled):
    backend = FakeBackend(tmp_path)
    backend.fail_ready = not cancelled
    if cancelled:
        backend.hold_download.clear()
    with application(tmp_path, backend) as (client, _, _):
        record = client.post('/api/local-models', json={'recipeId': 'moss-image-base'}).json()
        wait_state(client, record['id'], 'downloading' if cancelled else 'failed')
        if cancelled:
            assert client.post(f"/api/local-models/{record['id']}/stop").status_code == 204
        assert client.get('/api/model-configs').json() == []
    with application(tmp_path) as (client, _, _):
        assert client.get('/api/model-configs').json() == []
        assert deploy(client)['configId'] == record['configId']
        assert len(client.get('/api/model-configs').json()) == 1


def test_managed_configs_cannot_be_edited_or_deleted_as_external_services(tmp_path):
    with application(tmp_path) as (client, _, _):
        value = deploy(client)
        response = client.delete('/api/model-configs/' + value['configId'])
        assert response.status_code == 409 and response.json()['code'] == 'local_model_managed'
        response = client.delete('/api/model-services/' + value['configId'])
        assert response.status_code == 409
        assert client.delete('/api/local-models/' + value['id']).status_code == 204
        assert client.get('/api/model-configs').json() == []


def test_controls_keep_local_request_protection_and_reject_untrusted_arguments(tmp_path):
    with application(tmp_path) as (client, _, _):
        assert client.post('/api/local-models', json={'recipeId': 'moss-image-base'},
                           headers={'X-OpenDirector-Request': ''}).status_code == 403
        assert client.get('/api/local-models', headers={'Origin': 'https://untrusted.test'}).status_code == 403
        assert client.post('/api/local-models', json={'recipeId': '../../bad'}).status_code == 409
        assert client.post('/api/local-models', json={'recipeId': 'moss-image-base', 'command': 'arbitrary'}).status_code == 422


def test_music_missing_weights_does_not_register_or_break_shared_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    with application(tmp_path) as (client, service, backend):
        async def failed_download(*args):
            raise RuntimeError('offline')

        monkeypatch.setattr(backend, 'download', failed_download)
        response = client.post('/api/local-models', json={'recipeId': 'yue2-3b'})
        failed = wait_state(client, response.json()['id'], 'failed')
        assert failed['errorCode'] == 'local_model_download'
        assert not failed['installed'] and not backend.launched
        assert service.runtime_state == 'ready'
        assert client.get('/api/model-configs').json() == []


def prepare_music_files(backend, recipe):
    for artifact in (recipe, *recipe['dependencies']):
        folder = backend.cache / ('models--' + artifact['modelId'].replace('/', '--')) / 'snapshots' / artifact['revision']
        folder.mkdir(parents=True)
        for name in artifact['requiredFiles']:
            (folder / name).write_bytes(b'fixture')


def test_music_launch_is_scoped_to_recipe_and_pinned_cache(tmp_path, monkeypatch):
    monkeypatch.delenv("TORCHDYNAMO_DISABLE", raising=False)
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    backend = LocalInferenceBackend(tmp_path)
    recipes = {r['id']: r for r in load_catalog()['models']}
    music = recipes['yue2-3b']
    asr = recipes['qwen3-asr-0.6b']
    backend.python = tmp_path / 'shared/bin/python'
    prepare_music_files(backend, music)
    dependency = backend.snapshot_directory(music['dependencies'][0])
    tokenizer = backend.snapshot_directory(music) / 'qwen.tiktoken'
    tokenizer.unlink()
    assert not backend.weights_available(music)
    tokenizer.write_bytes(b'fixture')
    weights = dependency / 'model.safetensors'
    weights.unlink()
    assert not backend.weights_available(music)
    weights.write_bytes(b'fixture')
    calls = []

    async def capture(*args, env, **kwargs):
        calls.append((args, env))
        stdout = asyncio.StreamReader()
        stdout.feed_data(b'{"childPid":12345}\n')
        return SimpleNamespace(stdout=stdout, returncode=None)

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', capture)
    backend.open()
    try:
        asr_path = backend.snapshot_directory(asr)
        asr_path.mkdir(parents=True)
        for recipe, path in [(music, backend.snapshot_directory(music)), (asr, asr_path)]:
            process = asyncio.run(backend.launch(recipe, path))
            process.log.close()
        (args, env), (other, other_env) = calls
        assert "TORCHDYNAMO_DISABLE" not in env and "TORCHDYNAMO_DISABLE" not in other_env
        assert args[0] == str(backend.python)
        assert Path(args[args.index('--deploy-config') + 1]).name == 'yue2_mps.yaml'
        assert json.loads(args[args.index('--hf-overrides') + 1]) == {'yue2_vae_path': str(dependency)}
        assert str(dependency) not in env.values() and 'PYTHONPATH' not in env
        assert other[0] == str(backend.python) and '--deploy-config' not in other and '--hf-overrides' not in other
        assert str(dependency) not in other_env.values()
    finally:
        asyncio.run(backend.close())


def test_music_and_asr_share_one_install(tmp_path, monkeypatch):
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    with application(tmp_path) as (client, service, backend):
        recipe = service.recipes['yue2-3b']
        prepare_music_files(backend, recipe)
        assert backend.weights_available(recipe)
        record = deploy(client, 'yue2-3b')
        config = next(c for c in client.get('/api/model-configs').json() if c['id'] == record['configId'])
        assert config['protocol'] == 'vllm_omni_music'
        assert config['inputRules']['profile'] == 'vllm-omni-music'
        assert config['localDeployment']['operation'] == 'music'
        deploy(client, 'qwen3-asr-0.6b')
        assert backend.prepare_calls == backend.installs == 1


def test_asr_is_registered_as_transcription_not_speech_generation(tmp_path):
    with application(tmp_path) as (client, _, _):
        moss = deploy(client, 'moss-transcribe-diarize')
        qwen = deploy(client, 'qwen3-asr-0.6b')
        configs = {item['id']: item for item in client.get('/api/model-configs').json()}
        assert configs[moss['configId']]['modelId'] == 'OpenMOSS-Team/MOSS-Transcribe-Diarize'
        assert configs[qwen['configId']]['modelId'] == 'Qwen/Qwen3-ASR-0.6B'
        for model in configs.values():
            assert model['protocol'] == 'vllm_omni_asr' and model['inputRules']['profile'] == 'vllm-omni-asr'
        capabilities = client.get('/api/tools').json()['capabilities']
        assert {item['id'] for item in capabilities['audio.transcribe']} == set(configs)
        assert not capabilities.get('audio.speech')


def test_transcription_choices_track_live_deployments_without_hiding_settings(tmp_path):
    with application(tmp_path) as (client, service, _):
        remote = service.configs.save('audio', 'http://asr.test/v1', 'remote', '',
                                      connection_type='self_hosted', protocol='vllm_omni_asr')
        moss = deploy(client, 'moss-transcribe-diarize')
        qwen = deploy(client, 'qwen3-asr-0.6b')

        def assert_choices(expected):
            catalog = client.get('/api/tools').json()
            tool = next(item for item in catalog['tools'] if item['id'] == 'audio-transcribe')
            assert tool['available'] is bool(expected)
            choices = tool['models']['audio.transcribe']
            assert [item['id'] for item in choices] == expected
            assert [item['ready'] for item in choices] == [item != remote['id'] for item in expected]
            assert [item['id'] for item in catalog['capabilities'].get('audio.transcribe', [])] == expected

        assert_choices([moss['configId'], qwen['configId'], remote['id']])
        assert client.post(f"/api/local-models/{moss['id']}/stop").status_code == 204
        assert_choices([qwen['configId'], remote['id']])
        service.configs.delete(remote['id'])
        assert_choices([qwen['configId']])
        service.processes[qwen['id']].alive = False
        assert_choices([])
        assert len(client.get('/api/model-configs').json()) == 2


def test_runtime_lock_is_released_across_threads_and_exclusive(tmp_path):
    first = LocalInferenceBackend(tmp_path)
    second = LocalInferenceBackend(tmp_path)
    async def run():
        await asyncio.to_thread(first.open)
        with pytest.raises(ProjectError) as caught:
            await asyncio.to_thread(second.open)
        assert caught.value.code == 'local_model_locked'
        await first.close()
        assert await asyncio.to_thread(second.open) == []
        await second.close()
    asyncio.run(run())


@pytest.mark.parametrize('system,arch,h3_supported', [
    ('Windows', 'AMD64', True), ('Windows', 'x86_64', True), ('Windows', 'ARM64', False),
    ('Darwin', 'arm64', False), ('Linux', 'x86_64', False), ('Darwin', 'x86_64', False),
])
def test_library_reports_platform_support_without_starting_deployments(
    tmp_path: Path, system: str, arch: str, h3_supported: bool,
) -> None:
    omni_supported = system == 'Darwin' and arch == 'arm64'
    with application(tmp_path) as (client, service, backend):
        service.device.update(platform=system, arch=arch, supported=omni_supported)
        response = client.get('/api/local-models/catalog')
        assert response.status_code == 200
        models = response.json()['models']
        assert len(models) == 8
        cuda = [r for model in models for r in model['recipes']
                if r['engine'] == 'vllm-omni' and r['backend'] == 'cuda']
        assert len(cuda) == 7
        assert all(not r['platformSupported'] and 'Linux' in r['requirement'] for r in cuda)
        assert client.post('/api/local-models/recipes/moss-image-base-cuda-4step/actions',
                           json={'action': 'deploy'}).status_code == 409
        recipes = {recipe['id']: recipe for model in models for recipe in model['recipes']}
        assert ('moss-image-sft-comfyui' in recipes) is h3_supported
        if h3_supported:
            windows = recipes['moss-image-sft-comfyui']
            assert windows['capabilities'] == ['t2i']
            assert windows['acceleration'] == 'available'
            assert (windows['engine'], windows['backend']) == ('comfyui', 'cuda')
        h3 = recipes['comfyui-h3-lite']
        assert h3['platformSupported'] is h3_supported
        assert h3['capabilities'] == ['t2v', 'i2v', 'flf2v', 'r2v']
        assert h3['downloadBytes'] == catalog.artifact_bytes(catalog.artifacts_for(['t2v', 'r2v']))
        assert h3['license'] == catalog.LICENSE
        breeze = recipes['breeze-tts-2']
        assert breeze['platformSupported'] is omni_supported
        assert breeze['capabilities'] == ['tts']
        assert not breeze['referenceAudio'] and not breeze['dependencies']
        music = recipes['yue2-3b']
        assert music['capabilities'] == ['music']
        assert music['platformSupported'] is omni_supported
        assert music['dependencies'] == ['m-a-p/YuE2-Vae']
        qwen = recipes['qwen3-asr-0.6b']
        assert qwen['platformSupported'] is omni_supported
        assert qwen['capabilities'] == ['asr']
        assert qwen['downloadBytes'] == 1880619678
        nano = recipes['moss-tts-nano']
        assert nano['platformSupported'] is omni_supported
        assert nano['dependencies'] == ['OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano']
        assert nano['referenceAudio']
        assert not service.records and not backend.downloads and not backend.launched
        assert 'args' not in response.text
        assert 'configKey' not in response.text


def test_library_groups_by_model_id_and_rejects_ambiguous_recipes() -> None:
    first = catalog.library_recipe(system='Windows', arch='AMD64')
    second = replace(first, id='other-recipe', engine='other', capabilities=('t2v',))
    same_name = replace(first, id='third-recipe', model_id='different-model')
    models = model_library([first, second, same_name])
    assert len(models) == 2
    assert [recipe['engine'] for recipe in models[0]['recipes']] == ['comfyui', 'other']
    assert models[0]['recipes'][1]['capabilities'] == ['t2v']
    with pytest.raises(ValueError, match='Duplicate recipe ID'):
        model_library([first, first])
    with pytest.raises(ValueError, match='Conflicting model metadata'):
        model_library([first, replace(second, kind='image')])


def test_omni_adapter_reads_the_existing_record_without_launching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with application(tmp_path) as (client, service, backend):
        url = '/api/local-models/recipes/moss-image-base'
        assert client.get(url).json() == {'deployment': None}
        assert client.get('/api/local-models/recipes/missing').status_code == 404
        ready = deploy(client)

        disk_space = Mock(wraps=backend.disk_space)
        monkeypatch.setattr(backend, 'disk_space', disk_space)
        assert client.get(url).json()['deployment'] == ready
        disk_space.assert_not_called()
        assert len(backend.launched) == 1
        assert 'snapshot' not in ready


def test_comfy_adapter_reports_only_installed_modes_and_no_private_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def status(self: LocalH3Manager) -> dict[str, object]:
        return {'installed': True, 'source_version': catalog.COMFYUI_VERSION, 'env_ready': True, 'weights_bytes': 123,
                'capabilities': {'t2v': False, 'r2v': True}, 'running': True, 'root': 'private'}

    monkeypatch.setattr(LocalH3Manager, 'status', status)
    with application(tmp_path) as (client, service, backend):
        url = '/api/local-models/recipes/comfyui-h3-lite'
        assert client.get(url).json() == {'deployment': None}
        service.device.update(platform='Windows', arch='AMD64', supported=False)
        record = client.get(url).json()['deployment']
        assert record['capabilities'] == ['r2v']
        assert record['installed'] is True
        assert record['state'] == 'running'
        assert 'root' not in record
        assert not backend.launched


def test_actions_validate_recipe_identity_and_reuse_the_omni_lifecycle(tmp_path: Path) -> None:
    with application(tmp_path) as (client, service, backend):
        url = '/api/local-models/recipes/moss-image-base/actions'
        assert client.post(url, json={'action': 'deploy', 'command': 'no'}).status_code == 422
        assert client.post(url, json={'action': 'deploy', 'models': True}).status_code == 422
        value = client.post(url, json={'action': 'deploy'}).json()['deployment']
        ready = wait_state(client, value['id'], 'ready')
        other = url.replace('image-base', 'tts-nano')
        stop = {'action': 'stop', 'deploymentId': ready['id']}
        assert client.post(other, json=stop).status_code == 404
        service.busy = lambda config_id: True
        assert client.post(url, json=stop).status_code == 409
        service.busy = lambda config_id: False
        assert client.post(url, json=stop).json()['deployment']['state'] == 'stopped'
        assert client.post(url, json={**stop, 'action': 'start'}).status_code == 200
        wait_state(client, value['id'], 'ready')
        assert client.post(url, json={**stop, 'action': 'remove'}).json() == {'deployment': None}
        assert len(backend.downloads) == 1


def test_comfy_install_is_shared_by_both_routes_and_requires_consent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_H3_ROOT', str(tmp_path / 'h3'))
    entered = threading.Event()

    def install(self: Installer, *, accept_license: bool, capabilities: list[str], progress) -> None:
        assert accept_license and capabilities == ['t2v']
        progress({'step': 'environment'})
        entered.set()
        self._run([sys.executable, '-c', '''
import pathlib, sys, time
print("Collecting torch")
print("WARNING: https://example.org/private", file=sys.stderr)
print("Authorization: Bearer private-value")
for _ in range(500):
    if pathlib.Path(sys.argv[1]).exists():
        break
    time.sleep(.01)
''', tmp_path / 'release'])

    monkeypatch.setattr(Installer, 'install', install)
    with application(tmp_path) as (client, service, backend):
        url = '/api/local-models/recipes/comfyui-h3-lite/actions'
        request = {'action': 'deploy', 'capabilities': ['t2v']}
        assert client.post(url, json=request).status_code == 409
        service.device.update(platform='Windows', arch='AMD64', supported=False)
        assert client.post(url, json=request).status_code == 409
        assert client.post(url, json={**request, 'acceptLicense': 'true'}).status_code == 422
        assert client.post('/api/local-h3/install', json={'acceptLicense': 'true'}).status_code == 422
        assert client.post('/api/local-h3/uninstall', json={'models': 'true'}).status_code == 422
        assert client.post('/api/local-h3/uninstall', json={'framework': 1}).status_code == 422
        assert not entered.is_set()
        try:
            result = client.post(url, json={**request, 'acceptLicense': True})
            assert result.json()['deployment']['state'] == 'downloading'
            assert entered.wait(1)
            logs = url.removesuffix('/actions') + '/logs'
            for _ in range(200):
                part, = client.get(logs).json()['parts']
                if len(part['rows']) >= 4:
                    break
                time.sleep(.01)
            assert part['phase'] == 'environment'
            assert part['rows'][1:] == [
                ['info', 'Collecting torch'], ['warn', 'WARNING: [URL]'], ['info', '[REDACTED]']]
            assert client.get('/api/local-h3/status').json()['install']['running']
            assert client.post('/api/local-h3/stop').status_code == 409
            assert client.post('/api/local-h3/uninstall', json={'models': True}).status_code == 409
            assert client.post('/api/local-h3/install', json={'acceptLicense': True}).status_code == 409
        finally:
            (tmp_path / 'release').touch()
            engine, _ = client.app.state.local_engines.resolve('comfyui-h3-lite')
            engine.worker.join(5)
        assert client.get(url.removesuffix('/actions')).json()['deployment']['state'] == 'failed'


@pytest.mark.parametrize('managed', [True, False])
def test_legacy_and_shared_comfy_actions_protect_active_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, managed: bool,
) -> None:
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_H3_ROOT', str(tmp_path / 'h3'))
    monkeypatch.setattr(LocalH3Manager, 'stop', lambda self: pytest.fail('busy runtime stopped'))
    with application(tmp_path) as (client, service, backend):
        service.device.update(platform='Windows', arch='AMD64', supported=False)
        engine, recipe = client.app.state.local_engines.resolve('comfyui-h3-lite')
        config = service.configs.save('video', 'http://127.0.0.1:18188', recipe.model_id, '',
                                      connection_type='self_hosted', protocol='comfyui',
                                      auth_mode='none', local_capabilities=['t2v'] if managed else None)
        assert bool(engine.connections()) is managed
        engine.busy = lambda key: key == config['id']
        url = '/api/local-models/recipes/comfyui-h3-lite/actions'
        assert client.post(url, json={'action': 'stop', 'deploymentId': recipe.id}).status_code == 409
        assert client.post('/api/local-h3/stop').status_code == 409
        assert client.post('/api/local-h3/uninstall', json={'models': True}).status_code == 409


@pytest.mark.parametrize('output', ['', 'invalid', 'null', '[4242]', '[]'])
def test_windows_cleanup_requires_a_confirmed_empty_process_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str,
) -> None:
    manager = LocalH3Manager(tmp_path / 'h3')
    marker = manager.root / 'runtime' / 'marker'
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b'in use')
    monkeypatch.setattr(manager.supervisor, 'running', lambda: None)
    monkeypatch.setattr(supervisor, 'os', SimpleNamespace(name='nt', environ={}, getpid=lambda: 1))
    monkeypatch.setattr(supervisor, '_command_output', lambda *args, **kwargs: output)
    if output == '[]':
        manager.uninstall(framework=True)
        assert not marker.exists()
    else:
        with pytest.raises(LocalH3Error) as blocked:
            manager.uninstall(framework=True)
        assert blocked.value.code == 'local_model_busy'
        assert marker.read_bytes() == b'in use'


@pytest.mark.parametrize('operation', ['uninstall', 'relocate'])
def test_unresponsive_comfy_process_keeps_its_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str,
) -> None:
    manager = LocalH3Manager(tmp_path / 'h3')
    marker = manager.root / 'runtime' / 'marker'
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b'in use')
    process = Mock(pid=4242)
    process.poll.return_value = None
    process.wait.side_effect = subprocess.TimeoutExpired('comfy', 30)
    manager.supervisor._process = process
    monkeypatch.setattr(manager.supervisor, 'healthy', lambda *args, **kwargs: False)
    monkeypatch.setattr(manager.supervisor, 'runtime_pids', lambda: [])
    monkeypatch.setattr(supervisor, '_terminate', Mock())
    monkeypatch.setattr('opendirector.local_h3.manager.save_root', Mock())
    with pytest.raises(LocalH3Error) as blocked:
        if operation == 'uninstall':
            manager.uninstall(framework=True)
        else:
            manager.relocate(str(tmp_path / 'new-root'))
    assert blocked.value.code == 'local_model_busy'
    assert manager.supervisor._process is process
    assert marker.read_bytes() == b'in use'
    assert not (tmp_path / 'new-root').exists()


@pytest.mark.parametrize('reachable', [True, False])
def test_comfy_preserves_files_when_the_runtime_stays_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reachable: bool,
) -> None:
    manager = LocalH3Manager(tmp_path / 'h3')
    monkeypatch.setattr(manager.supervisor, 'stop', lambda: False)
    monkeypatch.setattr(manager.supervisor, 'stop_all', lambda: 0)
    monkeypatch.setattr(manager.supervisor, 'running', lambda: Mock() if reachable else None)
    monkeypatch.setattr(manager.supervisor, 'runtime_pids', lambda: [] if reachable else [4242])
    monkeypatch.setattr('opendirector.local_h3.manager.save_root', Mock())
    marker = manager.root / 'runtime' / 'marker'
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b'in use')
    target = tmp_path / 'new-root'

    with pytest.raises(LocalH3Error) as uninstall:
        manager.uninstall(framework=True)
    assert uninstall.value.code == 'local_model_busy'
    with pytest.raises(LocalH3Error) as relocate:
        manager.relocate(str(target))
    assert relocate.value.code == 'local_model_busy'
    assert not target.exists()
    assert marker.read_bytes() == b'in use'


def test_reference_only_install_registers_without_a_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_H3_ROOT', str(tmp_path / 'h3'))
    monkeypatch.setattr(Installer, 'env_ready', lambda self: True)
    monkeypatch.setattr(Installer, '_version', lambda self: catalog.COMFYUI_VERSION)
    monkeypatch.setattr(Installer, 'capability_ready', lambda self, mode, files: mode == 'r2v')

    def install(self: Installer, **kwargs: object) -> None:
        self.layout.ensure()
        self.layout.source.mkdir(exist_ok=True, parents=True)
        (self.layout.source / 'main.py').touch()
        self._write_enabled({'r2v'})

    monkeypatch.setattr(Installer, 'install', install)
    with application(tmp_path) as (client, service, backend):
        service.device.update(platform='Windows', arch='AMD64', supported=False)
        engine, recipe = client.app.state.local_engines.resolve('comfyui-h3-lite')
        revision = client.get('/api/local-models').json()['catalogRevision']
        value = client.post('/api/local-h3/install', json={'acceptLicense': True, 'capabilities': ['r2v']})
        assert value.status_code == 202
        engine.worker.join(5)
        assert engine.failure is None
        assert engine.manager.installer.status().installed
        assert [item['localCapabilities'] for item in engine.connections()] == [['r2v']]
        assert client.get('/api/local-models').json()['catalogRevision'] > revision


def test_cached_weights_and_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    backend = FakeBackend(tmp_path)
    backend.cache = tmp_path / 'cache'
    monkeypatch.delenv('OPENDIRECTOR_OMNI_PYTHON', raising=False)
    with application(tmp_path, backend) as (client, service, _):
        recipe = service.recipes['moss-tts-nano']
        dependency = recipe['dependencies'][0]
        for item in (recipe, dependency):
            folder = backend.cache / ('models--' + item['modelId'].replace('/', '--'))
            path = folder / 'snapshots' / item['revision']
            path.mkdir(parents=True)
            (path / 'weights').write_bytes(b'fixture')
            (path / 'alias').symlink_to('weights')
        url = '/api/local-models/weights'
        weights = client.get(url).json()
        assert len(weights) == 2 and all(w['bytes'] == 7 and not w['inUse'] for w in weights)
        assert all(not item['cleanupAvailable'] for item in weights)
        monkeypatch.setenv('OPENDIRECTOR_OMNI_PYTHON', sys.executable)
        assert not any(item['cleanupAvailable'] for item in client.get(url).json())
        backend.python.parent.mkdir(parents=True)
        backend.python.symlink_to(sys.executable)
        assert all(item['cleanupAvailable'] for item in client.get(url).json())
        service.device['supported'] = False
        assert all(not item['cleanupAvailable'] for item in client.get(url).json())
        service.device['supported'] = True
        action = '/api/local-models/recipes/moss-tts-nano/actions'
        deployment = client.post(action, json={'action': 'deploy'}).json()['deployment']['id']
        wait_state(client, deployment, 'ready')
        restart = {'action': 'restart', 'deploymentId': deployment}
        service.busy = lambda key: True
        assert client.post(action, json=restart).status_code == 409
        service.busy = lambda key: False
        assert client.post(action, json=restart).status_code == 200
        wait_state(client, deployment, 'ready')
        assert len(backend.downloads) == 1
        assert all(w['inUse'] for w in client.get(url).json())
        remove = {'modelId': dependency['modelId'], 'revision': dependency['revision'], 'confirm': True}
        assert client.post(url + '/remove', json=remove).status_code == 409
        assert client.post(action, json={**restart, 'action': 'remove'}).status_code == 200
        assert client.post(url + '/remove', json={**remove, 'confirm': False}).status_code == 422
        assert client.post(url + '/remove', json={**remove, 'modelId': '../other'}).status_code == 404
        assert client.post(url + '/remove', json={**remove, 'revision': '0' * 40}).status_code == 404
        clean = AsyncMock()
        monkeypatch.setattr(backend, 'remove_weights', clean)
        assert client.post(url + '/remove', json=remove).status_code == 204
        clean.assert_awaited_once_with(dependency['modelId'], dependency['revision'])


class FixtureEngine:
    """Second recipe for an existing model, registered only by tests."""
    catalog_revision = 0

    def __init__(self, recipe: Recipe, config_id: str | None = None) -> None:
        self.recipe = replace(recipe, id='fixture-image', engine='fixture', backend='cpu', acceleration=None,
                              actions=('start', 'stop'))
        self.config_id = config_id
        self.state = 'ready'

    def recipes(self) -> list[Recipe]:
        return [self.recipe]

    def recipe_for_config(self, config: dict[str, object]) -> str | None:
        return self.recipe.id if config['id'] == self.config_id else None

    def directories(self) -> dict[str, str]:
        return {'runtime': '/private/fixture', 'weights': '/private/weights'}

    async def deployment(self, recipe_id: str) -> dict[str, object]:
        assert recipe_id == self.recipe.id
        return {'id': 'fixture-install', 'recipeId': recipe_id, 'installed': True,
                'state': self.state, 'configId': self.config_id}

    async def execute(self, recipe: Recipe, command: LocalAction) -> None:
        assert recipe == self.recipe
        assert command.deployment_id == 'fixture-install'
        self.state = {'stop': 'stopped', 'start': 'ready'}[command.action]
        self.catalog_revision += 1


def test_public_inventory_and_control_use_installed_records_only(tmp_path: Path) -> None:
    with application(tmp_path) as (client, service, backend):
        control = '/api/local-models/control'
        command = dict(action='start', deploymentId='missing', recipeId='moss-image-base')
        assert client.post(control, json=command).status_code == 409
        assert client.post(control, json={**command, 'action': 'deploy'}).status_code == 422
        assert not backend.downloads
        record = deploy(client)
        inventory = client.get('/api/local-models/inventory').json()
        assert str(tmp_path) not in json.dumps(inventory)
        assert inventory['deployments'][0]['id'] == record['id']
        response = client.post(control, json={**command, 'action': 'stop', 'deploymentId': record['id']})
        assert response.json()['deployment']['state'] == 'stopped'


def test_windows_arm_does_not_advertise_x64_runtime(tmp_path: Path) -> None:
    with application(tmp_path) as (client, service, backend):
        service.device.update(platform='Windows', arch='ARM64', supported=False)
        models = client.get('/api/local-models/catalog').json()['models']
        assert not any(r['platformSupported'] for model in models for r in model['recipes'])
        response = client.post('/api/local-models/recipes/comfyui-h3-lite/actions',
                               json={'action': 'deploy', 'acceptLicense': True})
        assert response.status_code == 409
        assert not backend.downloads


def test_engine_restricts_library_actions_before_dispatch(tmp_path: Path) -> None:
    with application(tmp_path) as (client, service, backend):
        registry = client.app.state.local_engines
        _, recipe = registry.resolve('moss-image-base')
        extra = FixtureEngine(recipe)
        registry.engines += (extra,)
        models = client.get('/api/local-models/inventory').json()['models']
        options = next(model['recipes'] for model in models if model['modelId'] == recipe.model_id)
        options = [item for item in options if item['platformSupported']]
        assert [item.get('acceleration') for item in options] == ['missing', None]
        assert [item['actions'] for item in options] == [['deploy', 'start', 'stop', 'restart', 'remove'], ['start', 'stop']]
        url = '/api/local-models/recipes/fixture-image/actions'
        assert client.post(url, json={'action': 'deploy'}).status_code == 422
        assert client.post(url, json={'action': 'remove', 'deploymentId': 'fixture-install'}).status_code == 422
        assert extra.catalog_revision == 0
        assert not backend.downloads


def test_moss_acceleration_survives_reopen_and_can_be_changed(tmp_path, monkeypatch, moss_recipe):
    backend = FakeBackend(tmp_path)
    recipe = moss_recipe
    path = backend.root / 'adapters' / recipe['id'] / recipe['optionalAdapter']['file']
    path.parent.mkdir(parents=True)
    with path.open('wb') as f:
        f.truncate(recipe['optionalAdapter']['bytes'])
    seen = []
    launch = backend.launch

    async def capture(recipe, snapshot):
        seen.append(recipe.get('accelerated'))
        return await launch(recipe, snapshot)

    monkeypatch.setattr(backend, 'launch', capture)
    route = f"/api/local-models/recipes/{moss_recipe['id']}/actions"
    with application(tmp_path, backend) as (client, service, _):
        response = client.post(route, json={'action': 'deploy', 'accelerated': False})
        assert response.status_code == 200, response.text
        key = response.json()['deployment']['id']
        assert wait_state(client, key, 'ready')['accelerated'] is False
        assert client.post(route, json={'action': 'stop', 'deploymentId': key}).is_success
        wait_state(client, key, 'stopped')
    with application(tmp_path, backend) as (client, service, _):
        assert service.record(key)['accelerated'] is False
        assert client.post(route, json={'action': 'start', 'deploymentId': key, 'accelerated': True}).is_success
        assert wait_state(client, key, 'ready')['accelerated'] is True
        assert seen == [False, True]
        assert not backend.adapter_downloads


@pytest.mark.parametrize('choice', [None, True, False])
def test_moss_missing_adapter_defaults_on(tmp_path: Path, moss_recipe: ModelRecipe, choice: bool | None) -> None:
    with application(tmp_path) as (client, _, backend):
        route = f"/api/local-models/recipes/{moss_recipe['id']}/actions"
        data = {'action': 'deploy'}
        if choice is not None:
            data['accelerated'] = choice
        key = client.post(route, json=data).json()['deployment']['id']
        assert wait_state(client, key, 'ready')['accelerated'] is (choice is not False)
        assert backend.adapter_downloads == ([] if choice is False else [moss_recipe['id']])
        if choice is False:
            assert client.post(route, json={'action': 'stop', 'deploymentId': key}).is_success
            wait_state(client, key, 'stopped')
            assert client.post(route, json={'action': 'start', 'deploymentId': key, 'accelerated': True}).is_success
            wait_state(client, key, 'ready')
            assert backend.adapter_downloads == [moss_recipe['id']]
            assert len(backend.downloads) == 1


def test_moss_adapter_download_uses_pinned_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moss_recipe: ModelRecipe,
) -> None:
    backend = FakeBackend(tmp_path)
    adapter = moss_recipe['optionalAdapter']
    cached = backend.snapshot_directory(adapter) / adapter['file']
    manual = backend.root / 'adapters' / moss_recipe['id'] / adapter['file']
    manual.parent.mkdir(parents=True)
    manual.symlink_to(tmp_path / 'missing')
    monkeypatch.setenv('HF_HUB_CACHE', str(backend.cache))

    def fetch(*, repo_id: str, revision: str, filename: str) -> str:
        assert (repo_id, revision, filename) == (adapter['modelId'], adapter['revision'], adapter['file'])
        cached.parent.mkdir(parents=True)
        with cached.open('wb') as file:
            file.truncate(adapter['bytes'])
        return str(cached)

    monkeypatch.setitem(sys.modules, 'huggingface_hub', SimpleNamespace(hf_hub_download=fetch))
    assert backend.acceleration(moss_recipe) == 'missing'
    local_model_worker.download_adapter(adapter['modelId'], adapter['revision'], adapter['file'], adapter['bytes'])
    assert backend.acceleration(moss_recipe) == 'available'
    assert manual.is_symlink()
    with application(tmp_path, backend) as (client, service, _):
        assert service.weight_owners()[adapter['modelId'], adapter['revision']] == [moss_recipe['id']]
        deploy(client, moss_recipe['id'])
        assert not backend.adapter_downloads


def test_moss_adapter_failure_blocks_launch(
    tmp_path: Path, moss_recipe: ModelRecipe, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(recipe: ModelRecipe, on_progress: Progress) -> None:
        raise RuntimeError('offline')

    with application(tmp_path) as (client, _, backend):
        monkeypatch.setattr(backend, 'download_adapter', fail)
        key = client.post('/api/local-models', json={'recipeId': moss_recipe['id']}).json()['id']
        assert wait_state(client, key, 'failed')['errorCode'] == 'local_model_download'
        assert not backend.launched


def test_cuda_catalog_keeps_metal_visible_without_authorizing_metal(tmp_path, monkeypatch):

    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
    backend = CudaInferenceBackend(tmp_path)
    with application(tmp_path, backend) as (client, service, _):
        service.device.update(platform='Linux', arch='x86_64', supported=True)
        models = client.get('/api/local-models/catalog').json()['models']
        assert client.get('/api/local-models/inventory').json()['models'] == models
        assert client.get('/api/local-models?library=true').json()['library'] == models
        metal = [r for model in models for r in model['recipes'] if r['backend'] == 'metal']
        assert {r['id'] for r in metal} == {item['id'] for item in load_catalog()['models']}
        assert not any(r['platformSupported'] for r in metal)
        for model in models:
            supported = [r for r in model['recipes'] if r['engine'] == 'vllm-omni'
                         and r['backend'] == 'cuda' and r['platformSupported']]
            for source in model['recipes']:
                if source['backend'] != 'metal':
                    continue
                assert any(set(source['capabilities']) <= set(target['capabilities'])
                           and (not source['referenceAudio'] or target['referenceAudio'])
                           and {'deploy', 'start', 'stop'} <= set(target['actions'])
                           for target in supported), model['modelId']
        sft, = [model for model in models if model['modelId'] == MODEL]
        assert {r['backend']: r['platformSupported'] for r in sft['recipes']} == {'cuda': True, 'metal': False}
        assert client.post('/api/local-models/recipes/moss-image-base/actions',
                           json={'action': 'deploy'}).status_code == 409
        assert client.post('/api/local-models', json={'recipeId': 'moss-image-sft'}).status_code == 409
        assert not service.records



@pytest.fixture(autouse=True)
def isolated_h3_cache(tmp_path, monkeypatch):
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'appdata'))


def test_memory_endpoint_samples_without_refreshing_catalog(tmp_path, monkeypatch):
    with application(tmp_path) as (client, service, backend):
        sample = {'gpuName': None, 'totalBytes': 16 << 30, 'usedBytes': 7 << 30}
        probe = Mock(side_effect=[sample, None])
        monkeypatch.setattr(backend, 'memory_usage', probe)
        before = service.catalog_revision, service.revision
        assert client.get('/api/local-models/memory').json() == sample
        assert client.get('/api/local-models/memory').json() is None
        assert (service.catalog_revision, service.revision) == before


def test_cuda_empty_host_retry_start_and_registration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
    backend = CudaInferenceBackend(tmp_path)
    monkeypatch.setattr(backend, 'device', lambda: {'supported': True, 'platform': 'Linux', 'arch': 'x86_64'})
    monkeypatch.setattr(backend, 'disk_space', lambda: {'runtimeFreeBytes': 60 << 30, 'weightsFreeBytes': 80 << 30})
    monkeypatch.setattr(backend, 'check_gpu_memory', lambda minimum: None)
    recipe = next(r for r in backend.catalog['models'] if r['operation'] == 'music')
    attempts = []
    downloads = []
    launched = []

    async def run(args: list[str | Path], *, log_id: str, env: dict[str, str] | None = None,
                  on_progress: Progress | None = None, timeout: int | None = None) -> None:
        if 'sync' in args:
            assert '--frozen' in args and args[args.index('--python') + 1] == '3.12' and CUDA_PROJECT in args
            assert env['UV_PYTHON_DOWNLOADS'] == 'automatic'
            assert Path(env['UV_PROJECT_ENVIRONMENT']).is_relative_to(backend.root)
            assert Path(env['UV_PYTHON_INSTALL_DIR']).is_relative_to(backend.root)
            attempts.append(log_id)
            if len(attempts) == 1:
                raise RuntimeError('interrupted install')
            backend.python.parent.mkdir(parents=True)
            backend.python.touch(mode=0o700)
            (backend.runtime / 'bin/vllm').touch()
            for name in backend.missing_packages():
                package = backend.runtime / 'lib/python3.12/site-packages' / name.replace('-', '_')
                package.mkdir(parents=True)
                (package / '__init__.py').touch()
        elif 'verify' in args:
            assert args[0] == backend.python
        else:
            assert 'download' in args and 'HF_HUB_OFFLINE' not in backend.environment()
            assert args[5:7] == [recipe['modelId'], recipe['revision']]
            assert json.loads(args[7]) == recipe['dependencies']
            downloads.append(log_id)
            for item in [recipe, *recipe['dependencies']]:
                snapshot = backend.snapshot_directory(item)
                snapshot.mkdir(parents=True, exist_ok=True)
                for name in item['requiredFiles']:
                    (snapshot / name).write_bytes(b'fixture')
            on_progress(dict(artifact=recipe['modelId'], snapshot=str(backend.snapshot_directory(recipe).resolve()),
                             revision=recipe['revision']))

    async def spawn(item: ModelRecipe, args: list[str], env: dict[str, str], port: int,
                    token: str, image_adapter: None) -> FakeProcess:
        assert env['HF_HUB_OFFLINE'] == '1'
        assert item['modelId'] == recipe['modelId']
        launched.append(item['id'])
        return FakeProcess()

    monkeypatch.setattr(backend, '_run', run)
    monkeypatch.setattr(backend, 'spawn_worker', spawn)
    monkeypatch.setattr(backend, 'ready', AsyncMock())
    route = f"/api/local-models/recipes/{recipe['id']}/actions"
    with application(tmp_path, backend) as (client, service, _):
        assert not backend.runtime.exists()
        response = client.post(route, json={'action': 'deploy'})
        key = response.json()['deployment']['id']
        assert wait_state(client, key, 'failed')['errorCode'] == 'local_model_runtime'
        assert not downloads and not launched and not service.record(key)['registered']
        assert client.post(route, json={'action': 'deploy'}).is_success
        wait_state(client, key, 'ready')
        assert service.record(key)['registered']
        assert json.loads(backend.sampling_config.read_text())['stages'][0]['default_sampling_params']['num_inference_steps'] == 4
        assert client.post(route, json={'action': 'stop', 'deploymentId': key}).is_success
        wait_state(client, key, 'stopped')
        assert client.post(route, json={'action': 'start', 'deploymentId': key}).is_success
        wait_state(client, key, 'ready')
        assert len(attempts) == 2 and downloads == [recipe['id']] and launched == [recipe['id']] * 2


def test_deployment_log_attempts(tmp_path):
    with application(tmp_path) as (client, service, backend):
        recipe = 'moss-tts-nano'
        endpoint = f'/api/local-models/recipes/{recipe}/logs'
        assert client.get(endpoint).json()['parts'] == []
        assert client.get('/api/local-models/recipes/unknown/logs').status_code == 404
        assert client.get(endpoint, params={'cursor': '-1'}).status_code == 422
        backend.hold_prepare.clear()
        deployment = client.post('/api/local-models', json={'recipeId': recipe}).json()
        for _ in range(100):
            if backend.preparing:
                break
            time.sleep(.01)
        assert backend.preparing
        runtime = backend.root / 'logs' / 'runtime.log'
        runtime.write_text('INFO setup\nAuthorization: Bearer private-value\n')
        response = client.get(endpoint)
        assert response.headers['cache-control'] == 'no-store'
        assert 'private-value' not in response.text
        data = response.json()
        assert data['parts'][-1]['rows'] == [['info', 'INFO setup'], ['info', '[REDACTED]']]
        offsets = ','.join(str(p['cursor']) for p in data['parts'])
        with runtime.open('a') as f:
            f.write('WARNING slow connection\n')
        delta = client.get(endpoint, params={'cursor': offsets}).json()['parts'][-1]
        assert delta['append'] and delta['rows'] == [['warn', 'WARNING slow connection']]
        backend.fail_ready = True
        backend.hold_prepare.set()
        wait_state(client, deployment['id'], 'failed')
        first = client.get(endpoint).json()
        assert first['options'][0]['error'] == 'local_model_start'
        backend.fail_ready = False
        client.post('/api/local-models', json={'recipeId': recipe})
        wait_state(client, deployment['id'], 'ready')
        (runtime.parent / (recipe + '.log')).write_text('INFO serving\n')
        latest = client.get(endpoint).json()
        assert latest['selected'] != first['selected']
        assert latest['parts'][-1]['phase'] == 'service'
        assert latest['parts'][-1]['rows'] == [['info', 'INFO serving']]
        previous = client.get(endpoint, params={'attempt': first['selected']})
        assert 'serving' not in previous.text and 'INFO setup' in previous.text


def test_deployment_log_bounds_and_privacy(tmp_path):
    from opendirector.application.providers.deployment_logs import DeploymentLogs
    logs = DeploymentLogs(tmp_path, 'test')
    path = tmp_path / 'runtime.log'
    path.write_text('API_KEY=' + 'x' * 70000 + '\n'
                    'https://user:password@host/file?signature=token\n'
                    'https://host/download?key=value\n'
                    'Authorization: Bearer private-value\n'
                    'No module named uv\n', encoding='utf-8')
    part = logs.read()['parts'][0]
    assert part['truncated']
    assert part['rows'][-1] == ['error', 'No module named uv']
    assert 'xxx' not in str(part) and 'key=value' not in str(part)
    assert 'private-value' not in str(logs.read('shared', [path.read_bytes().index(b'private-value')]))
    (tmp_path / 'test.log').symlink_to(path)
    assert logs.read()['unavailable']


def test_shared_runtime_repair_waits_for_active_model_then_retries(tmp_path):
    with application(tmp_path) as (client, service, backend):
        first = deploy(client, 'moss-tts-nano')
        (backend.root / 'fake-runtime.json').unlink()
        second = client.post('/api/local-models', json={'recipeId': 'yue2-3b'}).json()
        failed = wait_state(client, second['id'], 'failed')
        assert failed['errorCode'] == 'local_runtime_in_use'
        assert backend.prepare_calls == 1 and service.processes[first['id']].alive
        assert client.post(f"/api/local-models/{first['id']}/stop").status_code == 204
        assert deploy(client, 'yue2-3b')['id'] == second['id']
        assert backend.prepare_calls == 2 and service.runtime_state == 'ready'


def test_comfyui_deployment_logs_split_install_and_service_output(tmp_path):
    from opendirector.application.providers.deployment_logs import DeploymentLogs

    logs = DeploymentLogs(tmp_path, 'moss-image-sft-comfyui', comfy=True)
    logs.mark('environment', begin=True)
    (tmp_path / 'runtime.log').write_text('$ uv pip install torch\nResolved 3 packages\n', encoding='utf-8')
    logs.mark('download')
    with (tmp_path / 'runtime.log').open('a', encoding='utf-8') as stream:
        stream.write('weights: model.safetensors: ready\n')
    logs.mark('service')
    (tmp_path / 'comfyui.log').write_text('Starting server\n', encoding='utf-8')
    data = logs.read()
    assert [part['phase'] for part in data['parts']] == ['environment', 'download', 'service']
    assert [part['file'] for part in data['parts']] == ['runtime.log', 'runtime.log', 'comfyui.log']
    assert data['parts'][0]['rows'] == [['info', '$ uv pip install torch'], ['info', 'Resolved 3 packages']]
    assert data['parts'][1]['rows'] == [['info', 'weights: model.safetensors: ready']]
    assert data['parts'][2]['rows'] == [['info', 'Starting server']]


def test_interrupted_comfy_attempt_keeps_original_log_after_upgrade(tmp_path):
    from opendirector.application.providers.deployment_logs import DeploymentLogs

    logs = DeploymentLogs(tmp_path, 'moss-image-sft-comfyui', comfy=True)
    previous = 'a' * 32
    logs.index.write_text(json.dumps([dict(id=previous, started=1, parts=[
        dict(phase='environment', start=0, end=4), dict(phase='download', start=4)])]))
    (tmp_path / 'comfyui.log').write_bytes(b'old\nweights\n')
    logs.mark('environment', begin=True)
    logs.append_runtime_line('new environment')
    with (tmp_path / 'comfyui.log').open('ab') as stream:
        stream.write(b'new server\n')
    assert logs.read()['parts'][0]['rows'] == [['info', 'new environment']]
    assert [part['rows'] for part in logs.read(previous)['parts']] == [
        [['info', 'old']], [['info', 'weights']]]

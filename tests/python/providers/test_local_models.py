import asyncio
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from contextlib import contextmanager
from dataclasses import replace
import json
import subprocess
import sys
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from opendirector.domain.providers.local_catalog import model_library
from opendirector.domain.providers.local_models import load_catalog
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.local_inference import LocalInferenceBackend
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.local_h3 import catalog, supervisor
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.installer import Installer
from opendirector.local_h3.manager import LocalH3Manager
from opendirector_api.main import create_app


pytestmark = pytest.mark.cpu


class FakeProcess:
    def __init__(self):
        self.alive = True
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


class FakeBackend(LocalInferenceBackend):
    def __init__(self, repository):
        super().__init__(repository)
        self.installs = 0
        self.downloads = []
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
        return str(self.root / 'models' / recipe['id']), recipe['revision']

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


def test_asr_is_registered_as_transcription_not_speech_generation(tmp_path):
    with application(tmp_path) as (client, _, _):
        value = deploy(client, 'moss-transcribe-diarize')
        model = next(item for item in client.get('/api/model-configs').json() if item['id'] == value['configId'])
        assert model['protocol'] == 'vllm_omni_asr' and model['inputRules']['profile'] == 'vllm-omni-asr'
        tools = client.get('/api/tools').json()
        assert tools['capabilities']['audio.transcribe'][0]['id'] == model['id']
        assert model['id'] not in [item['id'] for item in tools['capabilities'].get('audio.speech', [])]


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
        assert len(models) == 5
        recipes = {recipe['id']: recipe for model in models for recipe in model['recipes']}
        h3 = recipes['comfyui-h3-lite']
        assert h3['platformSupported'] is h3_supported
        assert h3['capabilities'] == ['t2v', 'i2v', 'flf2v', 'r2v']
        assert h3['downloadBytes'] == catalog.artifact_bytes(catalog.artifacts_for(['t2v', 'r2v']))
        assert h3['license'] == catalog.LICENSE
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
    hold = threading.Event()
    entered = threading.Event()

    def install(self: Installer, *, accept_license: bool, capabilities: list[str]) -> None:
        assert accept_license and capabilities == ['t2v']
        entered.set()
        hold.wait(5)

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
            assert client.get('/api/local-h3/status').json()['install']['running']
            assert client.post('/api/local-h3/stop').status_code == 409
            assert client.post('/api/local-h3/uninstall', json={'models': True}).status_code == 409
            assert client.post('/api/local-h3/install', json={'acceptLicense': True}).status_code == 409
        finally:
            hold.set()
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

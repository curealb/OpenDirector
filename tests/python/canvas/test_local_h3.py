import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from opendirector import local_hardware
from opendirector.local_h3 import hardware, modelscope, supervisor
from opendirector.local_h3.client import ComfyUIClient, video_outputs
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.workflow import align_frames, build_h3_workflow

pytestmark = pytest.mark.cpu

PAYLOAD = bytes(range(256)) * 4096


class _RangeHandler(BaseHTTPRequestHandler):
    payload = PAYLOAD

    def do_GET(self):
        header = self.headers.get('Range')
        if not header:
            self.send_response(200)
            self.send_header('Content-Length', str(len(self.payload)))
            self.end_headers()
            self.wfile.write(self.payload)
            return
        start, end = header.removeprefix('bytes=').split('-')
        start = int(start)
        end = int(end) if end else len(self.payload) - 1
        body = self.payload[start:end + 1]
        self.send_response(206)
        self.send_header('Content-Range', f'bytes {start}-{end}/{len(self.payload)}')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def range_server():
    server = ThreadingHTTPServer(('127.0.0.1', 0), _RangeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}'
    finally:
        server.shutdown()


def test_download_verifies_and_reports(tmp_path, range_server):
    destination = tmp_path / 'model.safetensors'
    events = []
    with httpx.Client() as client:
        status = modelscope.download(client, f'{range_server}/model', destination, size=len(PAYLOAD),
                                     sha256=hashlib.sha256(PAYLOAD).hexdigest(), workers=2,
                                     chunk_bytes=256 * 1024, progress=lambda done, total: events.append((done, total)))
    assert status == 'downloaded'
    assert destination.read_bytes() == PAYLOAD
    assert events[-1] == (len(PAYLOAD), len(PAYLOAD))
    assert not destination.with_name(destination.name + '.part').exists()

    with httpx.Client() as client:
        assert modelscope.download(client, f'{range_server}/model', destination, size=len(PAYLOAD),
                                   sha256=hashlib.sha256(PAYLOAD).hexdigest()) == 'reused'


def test_download_is_resumable(tmp_path, range_server):
    destination = tmp_path / 'model.safetensors'
    part = destination.with_name(destination.name + '.part')
    part.write_bytes(b''.join([PAYLOAD[:512 * 1024], b'\0' * (len(PAYLOAD) - 512 * 1024)]))
    part.with_name(part.name + '.json').write_text(json.dumps({
        'size': len(PAYLOAD), 'sha256': hashlib.sha256(PAYLOAD).hexdigest(),
        'done': [[0, 0, 256 * 1024 - 1], [1, 256 * 1024, 512 * 1024 - 1]]}))
    with httpx.Client() as client:
        modelscope.download(client, f'{range_server}/model', destination, size=len(PAYLOAD),
                            sha256=hashlib.sha256(PAYLOAD).hexdigest(), workers=2, chunk_bytes=256 * 1024)
    assert destination.read_bytes() == PAYLOAD


def test_download_rejects_bad_digest(tmp_path, range_server):
    destination = tmp_path / 'model.safetensors'
    with httpx.Client() as client, pytest.raises(LocalH3Error) as error:
        modelscope.download(client, f'{range_server}/model', destination, size=len(PAYLOAD),
                            sha256='0' * 64, workers=2, chunk_bytes=256 * 1024)
    assert error.value.code == 'local_h3_integrity'
    assert not destination.exists()


def test_download_stops_scheduling_after_a_source_fails_and_resumes_on_the_next(tmp_path, monkeypatch):
    monkeypatch.setattr(modelscope, 'RETRIES', 1)
    monkeypatch.setattr(modelscope.time, 'sleep', lambda _: None)
    data = b''.join(bytes([index]) * 4 for index in range(10))
    digest = hashlib.sha256(data).hexdigest()
    ranges = [f'bytes={start}-{start + 3}' for start in range(0, len(data), 4)]
    lock = threading.Lock()
    dead_ranges = []
    dead_completed = set()
    live_ranges = []

    def handler(request):
        host, rng = request.url.host, request.headers.get('range')
        if rng == 'bytes=0-0':
            return httpx.Response(206, content=data[:1],
                                  headers={'content-range': f'bytes 0-0/{len(data)}'})
        start, end = (int(value) for value in rng.removeprefix('bytes=').split('-'))
        if host == 'dead.example':
            with lock:
                dead_ranges.append(rng)
                if len(dead_ranges) <= 2:
                    dead_completed.add(rng)
                    return httpx.Response(206, content=data[start:end + 1])
            raise httpx.ConnectError('offline', request=request)
        live_ranges.append(rng)
        return httpx.Response(206, content=data[start:end + 1])

    destination = tmp_path / 'model.bin'
    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        with pytest.raises(LocalH3Error):
            modelscope.download(client, 'https://dead.example/model.bin', destination, size=len(data),
                                sha256=digest, workers=2, chunk_bytes=4)
        assert len(dead_ranges) < len(ranges)
        assert 3 <= len(dead_ranges) <= 4
        status = modelscope.download(client, 'https://live.example/model.bin', destination, size=len(data),
                                     sha256=digest, workers=2, chunk_bytes=4)

    assert status == 'downloaded' and destination.read_bytes() == data
    assert not (set(live_ranges) & dead_completed)
    assert set(live_ranges) | dead_completed == set(ranges)


@pytest.mark.parametrize('total', ['*', 'unknown', ''])
def test_download_rejects_an_unknown_range_total_before_fetching_ranges(tmp_path, total):
    data = b'hello world'
    calls = []

    def handler(request):
        calls.append(request.headers.get('range'))
        content_range = f'bytes 0-0/{total}' if total else 'bytes 0-0'
        return httpx.Response(206, content=data[:1], headers={'content-range': content_range})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client, \
            pytest.raises(LocalH3Error) as error:
        modelscope.download(client, 'https://broken.example/model.bin', tmp_path / 'model.bin',
                            size=len(data), sha256=hashlib.sha256(data).hexdigest(), workers=2, chunk_bytes=4)
    assert error.value.code == 'local_h3_download'
    assert calls == ['bytes=0-0']


def test_an_unknown_range_total_falls_back_to_the_next_source(tmp_path, monkeypatch):
    from opendirector import local_download_sources as sources
    from opendirector.local_h3 import catalog
    from opendirector.local_h3.installer import Installer

    monkeypatch.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(tmp_path))
    (tmp_path / 'download-sources.toml').write_text(
        '[policy]\nmode="custom"\n[sources.modelscope]\nmirrors=["https://backup.test"]', encoding='utf-8')
    data = b'hello world'
    item = catalog.Artifact('model.bin', len(data), hashlib.sha256(data).hexdigest())
    installer = Installer(tmp_path / 'windows')
    monkeypatch.setattr(installer, 'model_files', lambda *args, **kwargs: [item])
    requests = []

    async def probe(*args, **kwargs):
        return 0.1

    def fetch(request):
        host, rng = request.url.host, request.headers.get('range')
        requests.append((host, rng))
        if rng == 'bytes=0-0':
            total = '*' if host == 'backup.test' else str(len(data))
            return httpx.Response(206, content=data[:1], headers={'content-range': f'bytes 0-0/{total}'})
        start, end = (int(value) for value in rng.removeprefix('bytes=').split('-'))
        return httpx.Response(206, content=data[start:end + 1])

    monkeypatch.setattr(sources, 'endpoint_probe', probe)
    with httpx.Client(transport=httpx.MockTransport(fetch), follow_redirects=True) as client:
        installer._client = client
        results = installer.ensure_models()

    assert results == {'model.bin': 'downloaded'}
    assert (installer.layout.models / 'model.bin').read_bytes() == data
    assert requests[0] == ('backup.test', 'bytes=0-0')
    assert any(host == 'modelscope.cn' and rng != 'bytes=0-0' for host, rng in requests)
    assert not any(host == 'backup.test' and rng != 'bytes=0-0' for host, rng in requests)


def test_align_frames_follows_h3_grid():
    assert align_frames(5) == 124
    assert align_frames(2) % 17 == 5
    assert align_frames(10) % 17 == 5


def test_workflow_links_first_frame_and_turbo():
    workflow = build_h3_workflow(prompt='fox', width=864, height=480, frames=124, seed=7, steps=8,
                                 unet='u.safetensors', clip='c.safetensors', video_vae='v.safetensors',
                                 audio_vae='a.safetensors', lora='l.safetensors', first_frame='frame_1.jpg')
    assert workflow['6']['class_type'] == 'MiniMaxH3ImageToVideo'
    assert workflow['6']['inputs']['first_frame'] == ['20', 0]
    assert workflow['2']['class_type'] == 'LoraLoaderModelOnly'
    assert workflow['7']['inputs']['model'] == ['2', 0]
    assert workflow['8']['inputs']['steps'] == 8
    assert workflow['15']['class_type'] == 'SaveVideo'
    plain = build_h3_workflow(prompt='fox', width=864, height=480, frames=124, seed=7, steps=20,
                              unet='u.safetensors', clip='c.safetensors', video_vae='v.safetensors',
                              audio_vae='a.safetensors')
    assert '2' not in plain and plain['8']['inputs']['model'] == ['1', 0]


def test_client_reads_history_and_video_outputs():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == '/history/p1':
            return httpx.Response(200, json={'p1': {'status': {'completed': True}, 'outputs': {
                '15': {'images': [{'filename': 'h3_00001_.mp4', 'subfolder': 'h3', 'type': 'output'}],
                       'animated': [True]}}}})
        if request.url.path == '/view':
            return httpx.Response(200, content=b'mp4-bytes')
        return httpx.Response(404)

    import asyncio

    async def run():
        client = ComfyUIClient('http://127.0.0.1:9',
                               client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        history = await client.history('p1')
        outputs = video_outputs(history)
        return outputs, await client.view(outputs[0]['filename'], outputs[0]['subfolder'])

    outputs, data = asyncio.run(run())
    assert outputs[0]['filename'] == 'h3_00001_.mp4'
    assert data == b'mp4-bytes'
    assert calls == ['/history/p1', '/view']


def test_client_cancels_one_prompt():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.headers.get('x-opendirector-token')))
        return httpx.Response(200, json={'cancelled': True})

    import asyncio

    async def run():
        client = ComfyUIClient('http://127.0.0.1:9', token='secret',
                               client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        return await client.cancel('job-1')

    assert asyncio.run(run()) is True
    assert calls == [('POST', '/api/jobs/job-1/cancel', 'secret')]


def test_adapter_cancel_targets_its_job_only():
    import asyncio

    from opendirector.integrations.comfyui import ComfyLocalGeneration

    class FakeClient:
        def __init__(self):
            self.ids = []

        async def cancel(self, prompt_id):
            self.ids.append(prompt_id)
            return True

    fake = FakeClient()
    adapter = ComfyLocalGeneration(None, manager=object(), client_factory=lambda manager: fake)
    assert asyncio.run(adapter.cancel({}, 'job-1')) == 'accepted'
    assert asyncio.run(adapter.cancel({}, None)) == 'not-ready'
    assert fake.ids == ['job-1']


def test_auth_node_gates_api_paths(tmp_path, monkeypatch):
    import asyncio
    import sys
    import types

    pytest.importorskip('aiohttp')
    from aiohttp import web
    from opendirector.local_h3.supervisor import _AUTH_NODE

    app = web.Application()
    fake = types.ModuleType('server')
    fake.PromptServer = types.SimpleNamespace(instance=types.SimpleNamespace(app=app))
    monkeypatch.setitem(sys.modules, 'server', fake)
    monkeypatch.setenv('OPENDIRECTOR_H3_TOKEN', 'secret')
    exec(compile(_AUTH_NODE, 'opendirector_auth.py', 'exec'), {'__name__': 'opendirector_auth'})

    async def ok(request):
        return web.json_response({'ok': True})

    app.router.add_get('/prompt', ok)

    async def run():
        from aiohttp.test_utils import TestClient, TestServer
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            denied = (await client.get('/prompt')).status
            allowed = (await client.get('/prompt', headers={'X-OpenDirector-Token': 'secret'})).status
            return denied, allowed
        finally:
            await client.close()

    assert asyncio.run(run()) == (401, 200)


def test_supervisor_writes_loopback_auth_node(tmp_path):
    from opendirector.local_h3.installer import Installer
    from opendirector.local_h3.supervisor import Supervisor

    installer = Installer(tmp_path)
    supervisor = Supervisor(installer)
    supervisor._write_auth_node()
    node = installer.layout.source / 'custom_nodes' / 'opendirector_auth.py'
    text = node.read_text(encoding='utf-8')
    assert 'X-OpenDirector-Token' in text and '/prompt' in text


def test_frames_follow_image_roles():
    import base64

    from opendirector.integrations.comfyui import ComfyLocalGeneration

    adapter = ComfyLocalGeneration(None, manager=object())
    uri = 'data:image/png;base64,' + base64.b64encode(b'x').decode()
    first, last = adapter._frames({'images': [uri], 'imageRoles': ['last_frame']})
    assert first is None and last[1] == b'x'
    first, last = adapter._frames({'images': [uri, uri], 'imageRoles': ['first_frame', 'last_frame']})
    assert first[1] == b'x' and last[1] == b'x'


def test_adapter_requires_installed_runtime():
    from opendirector.domain.projects import ProjectError
    from opendirector.integrations.comfyui import ComfyLocalGeneration

    class Manager:
        def status(self):
            return {'installed': False}

    with pytest.raises(ProjectError) as error:
        ComfyLocalGeneration(None, manager=Manager()).validate('video', {})
    assert error.value.code == 'local_h3_not_installed'


def test_requirements_keep_torchsde():
    from opendirector.local_h3.installer import requirements_without_torch

    filtered = requirements_without_torch('torch\ntorchvision\ntorchsde==0.2.6\n# comment\ntorchaudio\n')
    assert 'torchsde==0.2.6' in filtered
    assert 'torch\n' not in filtered and 'torchvision' not in filtered and 'torchaudio' not in filtered


@pytest.mark.parametrize('ram_gib,vram_mb,has_low_ram,has_low_vram', [
    (32, 8151, True, True), (64, 24576, False, False), (32, 24576, True, False),
])
def test_memory_policy_for_small_machines(monkeypatch: pytest.MonkeyPatch, ram_gib: int, vram_mb: int,
                                          has_low_ram: bool, has_low_vram: bool) -> None:
    host = local_hardware.Host(system='Windows', arch='AMD64', memory_bytes=ram_gib << 30)
    card = local_hardware.NvidiaGpu(uuid='GPU-A', name='RTX', vram_mb=vram_mb, driver='580')
    monkeypatch.setattr(local_hardware, 'host', lambda: host)
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: (card,))
    assert ('--cache-none' in supervisor.low_memory_args()) is has_low_ram
    assert ('--disable-dynamic-vram' in supervisor.low_vram_args()) is has_low_vram


def test_runtime_state_accepts_bom(tmp_path, monkeypatch):
    from opendirector.local_h3.installer import Installer
    from opendirector.local_h3.supervisor import Supervisor

    installer = Installer(tmp_path)
    installer.layout.ensure()
    installer.layout.runtime_state.write_text('{"pid": 1, "port": 18188, "startedAt": 0}',
                                              encoding='utf-8-sig')
    supervisor = Supervisor(installer)
    monkeypatch.setattr(supervisor, 'healthy', lambda port, timeout=2: True)
    assert supervisor.running().port == 18188


def test_capability_artifact_sets():
    from opendirector.local_h3 import catalog

    frame = catalog.artifacts_for(['t2v', 'i2v', 'flf2v'])
    reference = catalog.artifacts_for(['r2v'])
    assert catalog.FRAME_MODEL in frame and catalog.REFERENCE_MODEL not in frame
    assert catalog.REFERENCE_MODEL in reference and catalog.REFERENCE_LORA in reference
    assert catalog.TEXT_ENCODER in frame and catalog.TEXT_ENCODER in reference
    assert len(frame) == len(set(frame))
    assert catalog.catalog()['models'][0]['capabilities'][3]['id'] == 'r2v'


def test_hardware_checks_pass_on_windows_x64(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    card = local_hardware.NvidiaGpu(uuid='GPU-A', name='NVIDIA GeForce RTX 5060', vram_mb=8151, driver='616.56')
    host = local_hardware.Host(system='Windows', arch='AMD64', memory_bytes=32 << 30)
    monkeypatch.setattr(local_hardware, 'host', lambda: host)
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: (card,))
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda root: 100 << 30)
    value = hardware.checks(['t2v', 'i2v', 'flf2v', 'r2v'], tmp_path)
    rows = {row['id']: row for row in value['checks']}
    assert rows['vram']['ok'] is True
    assert rows['ram']['ok'] is True
    assert rows['disk']['ok'] is True
    assert value['ok'] is True


def test_input_rules_follow_local_capabilities():
    from opendirector.domain.input_rules import input_rules

    base = {'kind': 'video', 'protocol': 'comfyui', 'modelId': 'minimax-h3-lite',
            'url': 'http://127.0.0.1:18188', 'apiKey': '',
            'connectionType': 'self_hosted', 'videoAdapter': 'auto'}
    frames = input_rules({**base, 'localCapabilities': ['t2v', 'i2v', 'flf2v']})
    reference = input_rules({**base, 'localCapabilities': ['t2v', 'r2v']})
    assert frames['videoModes'] == ['first_frame'] and frames['maxImages'] == 2
    assert reference['videoModes'] == ['first_frame', 'reference'] and reference['maxImages'] == 9


def test_local_h3_api_catalog_and_hardware(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENDIRECTOR_ROOT', str(tmp_path / 'data'))
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_H3_ROOT', str(tmp_path / 'h3'))
    from fastapi.testclient import TestClient
    from opendirector_api.main import create_app

    with TestClient(create_app(), headers={'x-opendirector-request': '1'}) as client:
        catalog = client.get('/api/local-h3/catalog')
        assert catalog.status_code == 200
        assert [item['id'] for item in catalog.json()['models'][0]['capabilities']] == ['t2v', 'i2v', 'flf2v', 'r2v']
        hardware = client.get('/api/local-h3/hardware?capabilities=t2v,i2v')
        assert hardware.status_code == 200
        assert {row['id'] for row in hardware.json()['checks']} >= {'os', 'gpu', 'vram', 'ram', 'disk', 'driver'}


def test_model_list_reports_stopped_local_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENDIRECTOR_ROOT', str(tmp_path / 'data'))
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_H3_ROOT', str(tmp_path / 'h3'))
    from fastapi.testclient import TestClient
    from opendirector_api.main import create_app

    with TestClient(create_app(), headers={'x-opendirector-request': '1'}) as client:
        saved = client.post('/api/model-configs', json={
            'kind': 'video', 'url': 'http://127.0.0.1:18999', 'modelId': 'minimax-h3-lite',
            'connectionType': 'self_hosted', 'protocol': 'comfyui', 'authMode': 'none'})
        assert saved.status_code == 200
        rows = client.get('/api/model-configs').json()
        local = next(item for item in rows if item['protocol'] == 'comfyui')
        assert local['localRuntimeRunning'] is False


def test_supervisor_adopts_running_service_without_state(tmp_path, monkeypatch):
    from opendirector.local_h3 import supervisor as module
    from opendirector.local_h3.installer import Installer

    installer = Installer(tmp_path)
    installer.layout.ensure()
    supervisor = module.Supervisor(installer, port=18188)
    monkeypatch.setattr(supervisor, 'healthy', lambda port, timeout=2: True)
    monkeypatch.setattr(supervisor, '_ours', lambda port: True)
    monkeypatch.setattr(module, '_pid_on_port', lambda port: 4242)
    running = supervisor.running()
    assert running is not None and running.pid == 4242 and running.port == 18188
    assert '18188' in installer.layout.runtime_state.read_text(encoding='utf-8')

    other = module.Supervisor(installer, port=18188)
    monkeypatch.setattr(other, 'healthy', lambda port, timeout=2: True)
    monkeypatch.setattr(other, '_ours', lambda port: False)
    installer.layout.runtime_state.unlink()
    assert other.running() is None


def test_model_payload_accepts_local_capabilities(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENDIRECTOR_ROOT', str(tmp_path / 'data'))
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_H3_ROOT', str(tmp_path / 'h3'))
    from fastapi.testclient import TestClient
    from opendirector_api.main import create_app

    body = {'kind': 'video', 'url': 'http://127.0.0.1:18999', 'modelId': 'minimax-h3-lite',
            'connectionType': 'self_hosted', 'protocol': 'comfyui', 'authMode': 'none',
            'localCapabilities': ['t2v', 'i2v', 'flf2v'], 'localRuntimeRunning': False}
    with TestClient(create_app(), headers={'x-opendirector-request': '1'}) as client:
        saved = client.post('/api/model-configs', json=body)
        assert saved.status_code == 200, saved.text
        check = client.post('/api/model-configs/availability/check',
                            json={**body, 'configId': saved.json()['id']})
        assert check.status_code == 200, check.text


def test_public_model_ignores_private_capability_fields():
    import uuid

    from opendirector.domain.creation.models import ModelConfigPublic
    from opendirector.domain.input_rules import input_rules

    config = {'id': str(uuid.uuid4()), 'kind': 'video', 'protocol': 'comfyui',
              'modelId': 'minimax-h3-lite', 'url': 'http://127.0.0.1:18188', 'apiKey': '',
              'connectionType': 'self_hosted', 'authMode': 'none', 'proxyMode': 'system',
              'videoAdapter': 'auto', 'localCapabilities': ['t2v', 'i2v'],
              'localRuntimeRunning': False}
    public = ModelConfigPublic.from_service(config, input_rules(config))
    assert public.modelId == 'minimax-h3-lite' and public.inputRules.profile == 'comfyui-h3'


def test_reference_workflow_uses_dotted_autogrow_keys():
    from opendirector.local_h3.workflow import build_h3_reference_workflow

    workflow = build_h3_reference_workflow(
        prompt='fox', width=640, height=384, frames=124, seed=7, steps=4,
        unet='u.safetensors', clip='c.safetensors', video_vae='v.safetensors',
        audio_vae='a.safetensors', lora=None, reference_images=['a.jpg', 'b.jpg'])
    inputs = workflow['6']['inputs']
    assert inputs['ref_images.ref_image_0'] == ['30', 0]
    assert inputs['ref_images.ref_image_1'] == ['31', 0]
    assert 'ref_image_0' not in inputs


def test_stop_all_clears_state_and_stops_orphans(tmp_path, monkeypatch):
    from opendirector.local_h3 import supervisor as module
    from opendirector.local_h3.installer import Installer

    installer = Installer(tmp_path)
    installer.layout.ensure()
    installer.layout.runtime_state.write_text('{"pid": 999, "port": 18998, "startedAt": 0}',
                                              encoding='utf-8')
    supervisor = module.Supervisor(installer)
    monkeypatch.setattr(supervisor, 'healthy', lambda port, timeout=2: False)
    killed = []
    monkeypatch.setattr(supervisor, 'runtime_pids', lambda: [4242])
    monkeypatch.setattr(module, '_terminate', lambda pid: killed.append(pid))
    assert supervisor.stop_all() == 1
    assert killed == [4242]
    assert not installer.layout.runtime_state.exists()


def test_uninstall_disables_capabilities_and_keeps_shared_files(tmp_path, monkeypatch):
    import json

    from opendirector.local_h3.installer import Installer

    installer = Installer(tmp_path)
    installer.layout.ensure()
    installer.layout.state.write_text(json.dumps({
        'enabledCapabilities': ['t2v', 'i2v', 'flf2v'], 'capabilities': ['t2v', 'i2v', 'flf2v']}),
        encoding='utf-8')
    monkeypatch.setattr(installer, 'capability_ready', lambda capability, files: capability in {'t2v', 'i2v', 'flf2v'})
    status = installer.uninstall(capabilities=['i2v'])
    assert status.capabilities['i2v'] is False
    assert status.capabilities['t2v'] is True
    state = json.loads(installer.layout.state.read_text(encoding='utf-8'))
    assert state['enabledCapabilities'] == ['flf2v', 't2v']
    installer.uninstall(capabilities=['t2v', 'flf2v'])
    state = json.loads(installer.layout.state.read_text(encoding='utf-8'))
    assert state['enabledCapabilities'] == []
    status = installer.uninstall(models=True)
    assert status.weights_bytes == 0 and not any(status.capabilities.values())


def test_uninstall_framework_removes_runtime(tmp_path):
    from opendirector.local_h3.installer import Installer

    installer = Installer(tmp_path)
    installer.layout.ensure()
    runtime = installer.layout.root / 'runtime'
    (runtime / 'comfyui').mkdir(parents=True)
    (runtime / 'comfyui' / 'main.py').write_text('x', encoding='utf-8')
    installer.uninstall(framework=True)
    assert not runtime.exists()


def test_local_h3_api_uninstall(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENDIRECTOR_ROOT', str(tmp_path / 'data'))
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_H3_ROOT', str(tmp_path / 'h3'))
    from fastapi.testclient import TestClient
    from opendirector_api.main import create_app

    with TestClient(create_app(), headers={'x-opendirector-request': '1'}) as client:
        empty = client.post('/api/local-h3/uninstall', json={})
        assert empty.status_code == 422
        result = client.post('/api/local-h3/uninstall', json={'capabilities': ['i2v']})
        assert result.status_code == 200, result.text
        assert result.json()['capabilities']['i2v'] is False


def test_relocate_moves_the_managed_root(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'localapp'))
    monkeypatch.delenv('OPENDIRECTOR_LOCAL_H3_ROOT', raising=False)
    old = tmp_path / 'old-h3'
    old.mkdir()
    (old / 'marker.txt').write_text('x', encoding='utf-8')
    new = tmp_path / 'new-h3'
    from opendirector.local_h3.manager import LocalH3Manager

    manager = LocalH3Manager(root=old)
    status = manager.relocate(str(new), move=True)
    assert status['root'] == str(new.resolve())
    assert not old.exists() and (new / 'marker.txt').is_file()
    with pytest.raises(ValueError):
        manager.relocate('relative/path', move=True)


def test_local_h3_api_relocate(tmp_path, monkeypatch):
    old = tmp_path / 'old-h3'
    old.mkdir()
    (old / 'marker.txt').write_text('x', encoding='utf-8')
    new = tmp_path / 'new-h3'
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'localapp'))
    monkeypatch.setenv('OPENDIRECTOR_ROOT', str(tmp_path / 'data'))
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_H3_ROOT', str(old))
    from fastapi.testclient import TestClient
    from opendirector_api.main import create_app

    with TestClient(create_app(), headers={'x-opendirector-request': '1'}) as client:
        result = client.put('/api/local-h3/root', json={'path': str(new), 'move': True})
        assert result.status_code == 200, result.text
        assert result.json()['root'] == str(new.resolve())
        assert (new / 'marker.txt').is_file()


def test_local_h3_api_status_and_license(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENDIRECTOR_ROOT', str(tmp_path / 'data'))
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_H3_ROOT', str(tmp_path / 'h3'))
    from fastapi.testclient import TestClient
    from opendirector_api.main import create_app

    headers = {'x-opendirector-request': '1'}
    with TestClient(create_app(), headers=headers) as client:
        status = client.get('/api/local-h3/status')
        assert status.status_code == 200
        body = status.json()
        assert body['installed'] is False and body['root'] == str(tmp_path / 'h3')
        rejected = client.post('/api/local-h3/install', json={'acceptLicense': False})
        assert rejected.status_code == 409
        assert rejected.json()['code'] == 'local_h3_license'


def test_supervisor_detaches_runtime_from_inherited_stdin(tmp_path, monkeypatch):
    import subprocess
    from opendirector.local_h3 import supervisor as module
    from opendirector.local_h3.installer import Installer

    installer = Installer(tmp_path)
    installer.layout.ensure()
    running = module.Supervisor(installer, port=18188)

    class Status:
        installed = True

    class Process:
        pid = 4242

        def poll(self):
            return None

    captured = {}
    real_popen = subprocess.Popen

    def fake_popen(args, **kwargs):
        if not any('main.py' in str(item) for item in args):
            return real_popen(args, **kwargs)
        captured.update(kwargs)
        return Process()

    monkeypatch.setattr(installer, 'status', lambda *args, **kwargs: Status())
    monkeypatch.setattr(module.Installer, 'platform_ok', True)
    monkeypatch.setattr(module, 'low_memory_args', lambda: [])
    monkeypatch.setattr(module, 'low_vram_args', lambda: [])
    monkeypatch.setattr(module, '_port_available', lambda port: True)
    monkeypatch.setattr(module, '_guard_child', lambda process: None)
    monkeypatch.setattr(module.subprocess, 'Popen', fake_popen)
    monkeypatch.setattr(running, 'healthy', lambda port, timeout=2: True)
    monkeypatch.setattr(running, '_ours', lambda port: False)
    monkeypatch.setattr(running, '_watch_exit', lambda process: None)

    started = running.start(timeout=5)

    assert started.pid == 4242 and started.port == 18188
    assert captured['stdin'] is subprocess.DEVNULL


def test_installer_child_processes_detach_stdin(tmp_path, monkeypatch):
    import subprocess
    from opendirector.local_h3 import installer as module
    from opendirector.local_h3.installer import Installer

    installer = Installer(tmp_path)
    python = installer.layout.python
    python.parent.mkdir(parents=True, exist_ok=True)
    python.touch()
    calls = []

    def fake_run(args, **kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess(args, 0, stdout='', stderr='')

    monkeypatch.setattr(module.subprocess, 'run', fake_run)
    installer._run(['python', '-m', 'pip', '--version'])
    assert installer._imports('torch') is True
    assert len(calls) == 2
    assert all(call['stdin'] is subprocess.DEVNULL for call in calls)



@pytest.fixture(autouse=True)
def isolated_h3_cache(tmp_path, monkeypatch):
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))

import asyncio
import hashlib
from types import SimpleNamespace

import httpx
import pytest

from opendirector import local_hardware
from opendirector.application.providers.local_engines import ComfyEngine, LocalAction, LocalEngines, MossEngine
from opendirector.domain.projects import ProjectError
from opendirector.domain.providers.local_catalog import model_library
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.local_h3 import catalog, moss
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.manager import LocalH3Manager
from opendirector.local_h3.moss_runtime import MossInstaller, MossManager
from opendirector.local_h3.supervisor import Running


pytestmark = pytest.mark.cpu


def gpu(mb, uuid='GPU-A', driver='580.0'):
    return local_hardware.NvidiaGpu(uuid=uuid, name='NVIDIA', driver=driver, vram_mb=mb)


@pytest.fixture(autouse=True)
def mock_gpu(monkeypatch, tmp_path):
    monkeypatch.delenv('CUDA_VISIBLE_DEVICES', raising=False)
    monkeypatch.setenv('HF_HOME', str(tmp_path / 'hf'))
    monkeypatch.delenv('HF_HUB_CACHE', raising=False)
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: (gpu(24576),))


def engine_for(tmp_path):
    host = SimpleNamespace(device={'platform': 'Windows', 'arch': 'AMD64'},
                           configs=ModelConfigs(tmp_path), busy=lambda _: False)
    return MossEngine(MossManager(tmp_path / 'moss'), host)


@pytest.mark.parametrize('active', ['image', 'video'])
def test_only_active_comfy_runtime_is_busy(tmp_path, active):
    configs = SimpleNamespace(list=lambda: [
        {'id': kind, 'kind': kind, 'protocol': 'comfyui'} for kind in ('video', 'image')
    ])
    host = SimpleNamespace(device={}, configs=configs, busy=lambda key: key == active)
    video = ComfyEngine(LocalH3Manager(), host)
    image = MossEngine(MossManager(tmp_path / 'moss'), host)
    busy, idle = (image, video) if active == 'image' else (video, image)
    idle.check_idle()
    with pytest.raises(ProjectError) as blocked:
        busy.check_idle()
    assert blocked.value.code == 'local_model_busy'


def test_windows_nvidia_gate_precedes_install(tmp_path, monkeypatch):
    engine = engine_for(tmp_path)
    for system, arch in [('Linux', 'x86_64'), ('Darwin', 'arm64'), ('Windows', 'ARM64')]:
        engine.device.update(platform=system, arch=arch)
        assert engine.recipes() == []
    engine.device.update(platform='Windows', arch='AMD64')
    recipe, = engine.recipes()
    assert recipe.acceleration == 'available'
    monkeypatch.setattr(MossInstaller, 'platform_ok', False)
    with pytest.raises(ProjectError) as stale:
        engine.manager.client()
    assert stale.value.code == 'local_moss_cuda'
    monkeypatch.setattr(MossInstaller, 'platform_ok', True)
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
    with pytest.raises(ProjectError) as rejected:
        asyncio.run(engine.execute(recipe, LocalAction(action='deploy')))
    assert rejected.value.code == 'local_moss_cuda'
    assert not engine.manager.root.exists()


@pytest.mark.parametrize(('mb', 'profile'), [
    (6144, 'int8-lowvram'), (8192, 'int8-lowvram'), (10236, 'int8'),
    (12288, 'int8'), (16376, 'bf16'), (24576, 'bf16'),
])
def test_moss_recipe_probes_once_and_accounts_for_variant(tmp_path, monkeypatch, mb, profile):
    probes = []
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: probes.append(1) or (gpu(mb),))
    engine = engine_for(tmp_path)
    for _ in range(3):
        recipe = model_library(engine.recipes())[0]['recipes'][0]
        assert recipe['memoryProfile'] == profile
        assert recipe['downloadBytes'] == (18_352_401_916 if profile == 'bf16' else 13_601_445_066)
        assert recipe['adapterBytes'] == moss.LORA.size
    assert len(probes) == 1


def test_moss_device_visibility_and_driver_filter(tmp_path, monkeypatch):
    installer = MossInstaller(tmp_path)
    monkeypatch.setattr(MossInstaller, 'platform_ok', True)
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: (
        gpu(6144), gpu(24576, 'GPU-B', '570.2'), gpu(12288, 'GPU-C'),
    ))
    assert installer.check_device().uuid == 'GPU-C'
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', 'GPU-A')
    assert installer.check_device().uuid == 'GPU-A'
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '-1')
    with pytest.raises(ProjectError):
        installer.check_device()


@pytest.mark.parametrize(('mb', 'profile'), [(6144, 'int8-lowvram'), (12288, 'int8'), (24576, 'bf16')])
def test_moss_lifecycle_with_range_download_and_persisted_modes(tmp_path, monkeypatch, mb, profile):
    engine = engine_for(tmp_path)
    engines = LocalEngines(engine)
    manager = engine.manager
    installer = manager.installer
    supervisor = manager.supervisor
    content = b'weight'
    digest = hashlib.sha256(content).hexdigest()
    files = tuple(catalog.Artifact(item.path, len(content), digest) for item in moss.ARTIFACTS)
    monkeypatch.setattr(moss, 'LORA', files[-1])
    monkeypatch.setattr(moss, 'ARTIFACTS', files)
    monkeypatch.setattr(moss, 'INT8', catalog.Artifact(moss.INT8.path, len(content), digest))
    files = moss.MemoryProfile(profile).artifacts
    monkeypatch.setattr(MossInstaller, 'platform_ok', True)
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: (gpu(4096), gpu(mb, 'GPU-B')))
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: 100 * 1024 ** 3)

    def source():
        installer.layout.source.mkdir(parents=True, exist_ok=True)
        (installer.layout.source / 'main.py').touch()
        (installer.layout.source / 'comfyui_version.py').write_text(f'__version__ = "{catalog.COMFYUI_VERSION}"')
        return catalog.COMFYUI_VERSION

    monkeypatch.setattr(installer, 'ensure_source', source)
    monkeypatch.setattr(installer, 'ensure_env', lambda: None)
    monkeypatch.setattr(installer, 'env_ready', lambda: True)
    monkeypatch.setattr(installer, '_run', lambda _: None)
    process = []

    def launch(*, cuda_uuid, vram_args):
        assert cuda_uuid == 'GPU-B'
        assert vram_args == (('--disable-dynamic-vram', '--lowvram', '--disable-smart-memory')
                             if profile == 'int8-lowvram' else ())
        process.append(Running(11, 18288, 0))
        return process[0]

    monkeypatch.setattr(supervisor, 'running', lambda: next(iter(process), None))
    monkeypatch.setattr(supervisor, 'start', launch)
    monkeypatch.setattr(supervisor, 'stop', lambda: bool(process and process.pop()))
    monkeypatch.setattr(supervisor, 'require_stopped', lambda: None)
    requests = []

    def fetch(request):
        requests.append(request.url.path)
        assert request.headers['range'] == 'bytes=0-5'
        return httpx.Response(206, content=content)

    def command(action, **kwargs):
        return asyncio.run(engines.execute(moss.RECIPE_ID, LocalAction(
            action=action, deployment_id=None if action == 'deploy' else moss.RECIPE_ID, **kwargs
        )))['deployment']

    with httpx.Client(transport=httpx.MockTransport(fetch)) as client:
        installer._client = client
        command('deploy', accelerated=False)
        engine.worker.join(5)
        assert not engine.installing
        record = asyncio.run(engines.deployment(moss.RECIPE_ID))
        assert record['state'] == 'ready'
        assert engine.cached_weight().inUse
        with pytest.raises(ProjectError) as busy:
            asyncio.run(engine.remove_cached_weight())
        assert busy.value.code == 'local_weights_busy'
        assert record['accelerated'] is False
        assert len(requests) == len(files) - 1
        config, = engine.connections()
        extra = [] if profile == 'bf16' else [profile]
        assert config['localCapabilities'] == ['t2i', *extra]
        assert any(path.endswith(files[0].path) for path in requests)
        assert manager.memory_profile == profile
        with monkeypatch.context() as patch:
            patch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
            assert MossManager(manager.root).memory_profile == profile
        assert engines.job_metadata(config) == {'localEngine': 'comfyui', 'localRecipeId': moss.RECIPE_ID}
        assert command('stop')['state'] == 'stopped'
        assert not MossManager(manager.root).accelerated
        assert command('start', accelerated=True)['state'] == 'ready'
        assert requests[-1].endswith(moss.LORA.filename)
        assert MossManager(manager.root).accelerated
        updated, = engine.connections()
        assert updated['id'] == config['id']
        assert updated['localCapabilities'] == ['t2i', 'accelerated', *extra]
        assert command('remove') is None
        assert not engine.connections()
        assert all((manager.layout.models / item.path).exists() for item in files)
        command('deploy')
        engine.worker.join(5)
        assert len(requests) == len(files)
        assert command('remove') is None
        assert not engine.cached_weight().inUse
        asyncio.run(engine.remove_cached_weight())
        assert engine.cached_weight() is None
        assert not any((manager.layout.models / item.path).exists() for item in files)


@pytest.mark.parametrize(('step', 'state'), [('source', 'preparing'), ('weights', 'downloading'), ('installed', 'starting')])
def test_moss_deployment_progress(tmp_path, step, state):
    engine = engine_for(tmp_path)
    engine.worker = SimpleNamespace(is_alive=lambda: True)
    engine.progress = lambda: {'step': step, 'downloaded': 12, 'total': 24}
    record = asyncio.run(engine.deployment(moss.RECIPE_ID))
    assert record['state'] == state
    if step == 'weights':
        assert record['progress']['completedBytes'] == 12
        assert record['progress']['totalBytes'] == 24


def test_moss_bad_hash_does_not_publish_weights(tmp_path, monkeypatch):
    installer = MossInstaller(tmp_path)
    bad = catalog.Artifact(moss.LORA.path, 3, '0' * 64)
    monkeypatch.setattr(moss, 'LORA', bad)
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(206, content=b'bad'))) as client:
        installer._client = client
        with pytest.raises(LocalH3Error) as error:
            installer.ensure_models(capabilities=['accelerated'])
    assert error.value.code == 'local_h3_integrity'
    assert not (installer.layout.models / bad.path).exists()

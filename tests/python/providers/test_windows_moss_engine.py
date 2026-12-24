import asyncio
import hashlib
import sys
from types import SimpleNamespace

import httpx
import pytest

from opendirector import local_download_sources, local_hardware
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
    monkeypatch.delenv('HF_ENDPOINT', raising=False)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'appdata'))
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(tmp_path))
    (tmp_path / 'download-sources.toml').write_text('[policy]\nmode="official-only"', encoding='utf-8')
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


@pytest.mark.parametrize(('mb', 'profile', 'mirror_available'), [
    (6144, 'int8-lowvram', False), (12288, 'int8', True), (24576, 'bf16', True),
])
def test_moss_lifecycle_with_range_download_and_persisted_modes(tmp_path, monkeypatch, mb, profile, mirror_available):
    (tmp_path / 'download-sources.toml').unlink()
    monkeypatch.delenv('HF_HUB_OFFLINE', raising=False)

    async def probe(client, name, endpoint, sample, timeout):
        assert name == 'huggingface' and endpoint == 'https://hf-mirror.com'
        return 0.1 if mirror_available else None

    monkeypatch.setattr(local_download_sources, 'endpoint_probe', probe)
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
        assert request.url.host == ('hf-mirror.com' if mirror_available else 'huggingface.co')
        if request.headers['range'] == 'bytes=0-0':
            return httpx.Response(206, headers={'content-range': 'bytes 0-0/6'}, content=content[:1])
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
        logs = asyncio.run(engines.logs(moss.RECIPE_ID, '', (), ''))
        assert [part['phase'] for part in logs['parts']] == ['environment', 'download', 'start', 'service']
        assert any(files[0].path in text for _, text in logs['parts'][1]['rows'])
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
        monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: 1024 ** 3)
        command('deploy')
        engine.worker.join(5)
        assert asyncio.run(engines.deployment(moss.RECIPE_ID))['state'] == 'ready'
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


def test_portable_transfer_reports_current_file_and_resets_on_retry(tmp_path, monkeypatch):
    from opendirector.local_h3 import installer as module

    engine = engine_for(tmp_path)
    engine.worker = SimpleNamespace(is_alive=lambda: True)
    installer = engine.manager.installer
    attempts = []

    def transfer(client, url, target, *, size, sha256, progress):
        progress(0, size)
        progress(100, size)
        current = asyncio.run(engine.deployment(moss.RECIPE_ID))['progress']
        assert current['artifact'] == module.PORTABLE.filename
        assert current['completedBytes'] == 100 and current['totalBytes'] == size
        assert current['phase'] == 'downloading_package' and 'secret' not in str(current)
        attempts.append(current['sourceHost'])
        if len(attempts) == 1:
            raise LocalH3Error('local_h3_download', path=target.name)

    monkeypatch.setattr(module.modelscope, 'download', transfer)
    with pytest.raises(LocalH3Error):
        installer._package(None, 'https://secret@mirror.test/', module.PORTABLE, tmp_path)
    assert installer.transfer is None
    installer._package(None, 'https://official.test/', module.PORTABLE, tmp_path)
    assert attempts == ['mirror.test', 'official.test']
    assert installer.transfer is None


def test_moss_space_error_identifies_weight_volume_and_missing_bytes(tmp_path, monkeypatch):
    engine = engine_for(tmp_path)
    installer = engine.manager.installer
    models = installer.layout.models
    monkeypatch.setattr(MossInstaller, 'platform_ok', True)
    monkeypatch.setattr(local_hardware, 'existing_parent', lambda path: SimpleNamespace(
        stat=lambda: SimpleNamespace(st_dev=2 if path == models else 1)))
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda path: 100 if path == models else 50 << 30)
    cached = catalog.Artifact('cached', 4, hashlib.sha256(b'data').hexdigest())
    monkeypatch.setattr(installer, 'model_files', lambda *args: [cached, moss.VAE])
    models.mkdir(parents=True)
    (models / cached.path).write_bytes(b'data')
    plan = installer.space_plan([cached, moss.VAE])
    runtime_download = sum(item.size for item in catalog.RUNTIME_ARTIFACTS)
    assert plan['runtime']['state'] == 'missing'
    assert plan['runtime']['remainingDownloadBytes'] == runtime_download
    runtime_volume, weight_volume = plan['volumes']
    assert runtime_volume['newDownloadBytes'] == runtime_download
    assert runtime_volume['installPeakBytes'] == catalog.EXTRA_BYTES
    assert runtime_volume['deficitBytes'] == 0
    assert weight_volume['newDownloadBytes'] == moss.VAE.size
    assert weight_volume['cachedBytes'] == cached.size
    assert weight_volume['installPeakBytes'] == moss.VAE.size
    assert weight_volume['deficitBytes'] == moss.VAE.size - 100
    assert plan['totals']['newDownloadBytes'] == moss.VAE.size + runtime_download
    assert plan['totals']['longTermBytes'] == cached.size + moss.VAE.size + catalog.EXTRA_BYTES
    assert plan['ok'] is False
    with pytest.raises(LocalH3Error) as raised:
        installer.install(accept_license=True)
    assert raised.value.code == 'local_h3_space'
    assert raised.value.params['volume'] == models.resolve().anchor
    assert raised.value.params['freeBytes'] == 100
    assert raised.value.params['requiredBytes'] == moss.VAE.size


def test_moss_space_plan_deducts_partial_runtime_cache(tmp_path, monkeypatch):
    import json

    from opendirector.local_h3 import modelscope

    monkeypatch.setattr(modelscope, 'CHUNK_BYTES', 1024 * 1024)
    installer = MossInstaller(tmp_path)
    item = catalog.Artifact('weight', 4, hashlib.sha256(b'data').hexdigest())
    monkeypatch.setattr(installer, 'model_files', lambda *args: [item])
    root = installer.layout.root
    runtime_dir = root / 'runtime'
    portable = catalog.PORTABLE
    part = runtime_dir / (portable.filename + '.part')
    runtime_dir.mkdir(parents=True)
    with part.open('wb') as handle:
        handle.truncate(portable.size)
    part.with_name(part.name + '.json').write_text(json.dumps({
        'size': portable.size, 'sha256': portable.sha256,
        'done': [[0, 0, modelscope.CHUNK_BYTES - 1]]}), encoding='utf-8')
    free = 40 << 30
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: free)
    expected_required = 4 + catalog.EXTRA_BYTES - modelscope.CHUNK_BYTES
    remaining_runtime = sum(artifact.size for artifact in catalog.RUNTIME_ARTIFACTS) - modelscope.CHUNK_BYTES
    plan = installer.space_plan([item])
    assert plan['runtime']['state'] == 'partial'
    assert plan['runtime']['cachedBytes'] == modelscope.CHUNK_BYTES
    assert plan['runtime']['remainingDownloadBytes'] == remaining_runtime
    assert plan['runtime']['reserveBytes'] == catalog.EXTRA_BYTES - modelscope.CHUNK_BYTES
    assert plan['runtime']['longTermBytes'] == catalog.EXTRA_BYTES
    assert plan['volumes'][0]['installPeakBytes'] == expected_required
    assert plan['volumes'][0]['newDownloadBytes'] == 4 + remaining_runtime
    assert plan['volumes'][0]['deficitBytes'] == 0
    assert plan['totals']['longTermBytes'] == 4 + catalog.EXTRA_BYTES
    assert plan['ok'] is True
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: expected_required - 1)
    plan = installer.space_plan([item])
    assert plan['volumes'][0]['deficitBytes'] == 1
    assert plan['ok'] is False


def test_moss_install_does_not_deduct_stale_runtime_tree(tmp_path, monkeypatch):
    installer = MossInstaller(tmp_path)
    old_tree = installer.layout.portable
    old_tree.mkdir(parents=True)
    with (old_tree / 'old.bin').open('wb') as handle:
        handle.truncate(6 << 30)
    monkeypatch.setattr(MossInstaller, 'platform_ok', True)
    monkeypatch.setattr(local_hardware, 'existing_parent', lambda path: SimpleNamespace(
        stat=lambda: SimpleNamespace(st_dev=1)))
    free = 7 << 30
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: free)
    item = catalog.Artifact('weight', 4, hashlib.sha256(b'data').hexdigest())
    monkeypatch.setattr(installer, 'model_files', lambda *args, **kwargs: [item])
    monkeypatch.setattr(installer, 'ensure_source',
                        lambda: (_ for _ in ()).throw(AssertionError('source should not start')))
    plan = installer.space_plan([item])
    assert plan['runtime']['state'] == 'missing'
    assert plan['runtime']['cachedBytes'] == 0
    assert plan['runtime']['reserveBytes'] == catalog.EXTRA_BYTES
    assert plan['volumes'][0]['installPeakBytes'] == catalog.EXTRA_BYTES + item.size
    assert plan['volumes'][0]['deficitBytes'] == catalog.EXTRA_BYTES + item.size - free
    assert plan['totals']['newDownloadBytes'] == (
        item.size + sum(artifact.size for artifact in catalog.RUNTIME_ARTIFACTS))
    with pytest.raises(LocalH3Error) as error:
        installer.install(accept_license=True)
    assert error.value.code == 'local_h3_space'
    assert error.value.params['requiredBytes'] == catalog.EXTRA_BYTES + item.size


def test_moss_shared_volume_counts_corrupt_cache_before_setup(tmp_path, monkeypatch):
    installer = MossInstaller(tmp_path)
    item = catalog.Artifact('weight', 4, hashlib.sha256(b'data').hexdigest())
    models = installer.layout.models
    models.mkdir(parents=True)
    (models / item.path).write_bytes(b'xxxx')
    monkeypatch.setattr(MossInstaller, 'platform_ok', True)
    monkeypatch.setattr(installer, 'model_files', lambda *args: [item])
    free = (12 << 30) + 4
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: free)
    plan = installer.space_plan([item])
    assert plan['volumes'][0]['installPeakBytes'] == free
    assert plan['volumes'][0]['deficitBytes'] == 0
    assert plan['volumes'][0]['cachedBytes'] == 0
    free -= 1
    assert installer.space_plan([item])['volumes'][0]['deficitBytes'] == 1
    with pytest.raises(LocalH3Error) as error:
        installer.install(accept_license=True)
    assert error.value.code == 'local_h3_space'
    assert not installer.layout.source.exists()
    assert (models / item.path).read_bytes() == b'xxxx'
    (models / item.path).write_bytes(b'data')
    monkeypatch.setattr(installer, 'runtime_ready', lambda: True)
    ready = installer.space_plan([item])
    assert ready['volumes'][0]['installPeakBytes'] == 0
    assert ready['totals']['newDownloadBytes'] == 0
    assert item.path in ready['verifiedArtifacts']


def test_moss_install_failure_keeps_child_output(tmp_path, monkeypatch):
    engine = engine_for(tmp_path)
    installer = engine.manager.installer

    def fail(**kwargs):
        installer._run([sys.executable, '-c', 'import sys; sys.exit("ERROR: missing wheel")'])

    monkeypatch.setattr(installer, 'install', fail)
    engine.install(False)
    logs = asyncio.run(LocalEngines(engine).logs(moss.RECIPE_ID, '', (), ''))
    assert logs['options'][0]['error'] == 'local_model_runtime'
    assert logs['parts'][0]['rows'] == [
        ['error', 'ERROR: missing wheel'], ['error', 'ERROR [local_h3_python]']]


def test_moss_corrupt_cached_weight_requires_replacement_space(tmp_path, monkeypatch):
    installer = MossInstaller(tmp_path)
    item = catalog.Artifact('cached', 4, hashlib.sha256(b'data').hexdigest())
    monkeypatch.setattr(moss, 'LORA', item)
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: 3)
    installer.layout.models.mkdir(parents=True)
    destination = installer.layout.models / item.path
    destination.write_bytes(b'xxxx')
    with pytest.raises(LocalH3Error) as error:
        installer.ensure_models(capabilities=['accelerated'])
    assert error.value.code == 'local_h3_space'
    assert error.value.params['requiredBytes'] == 4
    assert destination.read_bytes() == b'xxxx'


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


def _small_runtime(monkeypatch, extra_bytes=8 * 1024 * 1024):
    chunk = 1024 * 1024
    portable_payload = b'p' * (3 * chunk)
    portable = catalog.Artifact(catalog.PORTABLE.filename, len(portable_payload),
                                hashlib.sha256(portable_payload).hexdigest())
    extractor = catalog.Artifact('7zr.exe', chunk, hashlib.sha256(b'e' * chunk).hexdigest())
    msvc = catalog.Artifact('msvc.whl', chunk, hashlib.sha256(b'm' * chunk).hexdigest())
    monkeypatch.setattr(catalog, 'RUNTIME_ARTIFACTS', (portable, extractor, msvc))
    monkeypatch.setattr(catalog, 'EXTRA_BYTES', extra_bytes)
    return portable, extractor, msvc


def test_moss_space_plan_cold_install_separates_traffic_long_term_and_peak(tmp_path, monkeypatch):
    from opendirector.local_h3 import hardware
    from opendirector.local_h3.hardware import installation_space

    portable, extractor, msvc = _small_runtime(monkeypatch)
    installer = MossInstaller(tmp_path)
    weight = catalog.Artifact('weight', 100, hashlib.sha256(b'w' * 100).hexdigest())
    monkeypatch.setattr(local_hardware, 'existing_parent', lambda path: SimpleNamespace(
        stat=lambda: SimpleNamespace(st_dev=1)))
    free = 100 * 1024 * 1024
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: free)
    runtime_download = portable.size + extractor.size + msvc.size
    plan = installer.space_plan([weight], capabilities=['t2i'])
    assert plan['runtime'] == {
        'ready': False, 'state': 'missing', 'cachedBytes': 0,
        'remainingDownloadBytes': runtime_download,
        'reserveBytes': catalog.EXTRA_BYTES,
        'longTermBytes': catalog.EXTRA_BYTES,
    }
    assert plan['totals']['newDownloadBytes'] == weight.size + runtime_download
    assert plan['totals']['newDownloadBytes'] != weight.size
    assert plan['totals']['newDownloadBytes'] != plan['totals']['installPeakBytes']
    assert plan['totals']['longTermBytes'] == weight.size + catalog.EXTRA_BYTES
    assert plan['totals']['installPeakBytes'] == weight.size + catalog.EXTRA_BYTES
    volume = plan['volumes'][0]
    assert volume['newDownloadBytes'] == weight.size + runtime_download
    assert volume['longTermBytes'] == weight.size + catalog.EXTRA_BYTES
    assert volume['installPeakBytes'] == weight.size + catalog.EXTRA_BYTES
    assert volume['freeBytes'] == free and volume['deficitBytes'] == 0
    assert plan['capabilities'] == ['t2i'] and plan['ok'] is True
    _path, _free, peak = installation_space(
        installer.layout.root, installer.layout.models, [weight], False, runtime_cached=0)
    assert peak == plan['totals']['installPeakBytes']


def test_moss_space_plan_full_runtime_cache_deducts_archive_download(tmp_path, monkeypatch):
    portable, extractor, msvc = _small_runtime(monkeypatch)
    installer = MossInstaller(tmp_path)
    runtime_dir = installer.layout.root / 'runtime'
    runtime_dir.mkdir(parents=True)
    for item in (portable, extractor, msvc):
        target = runtime_dir / item.filename
        if item is portable:
            target.write_bytes(b'p' * portable.size)
        elif item is extractor:
            target.write_bytes(b'e' * extractor.size)
        else:
            target.write_bytes(b'm' * msvc.size)
    weight = catalog.Artifact('weight', 100, hashlib.sha256(b'w' * 100).hexdigest())
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: 100 * 1024 * 1024)
    plan = installer.space_plan([weight], capabilities=['t2i'])
    cached = portable.size + extractor.size + msvc.size
    assert plan['runtime']['state'] == 'partial'
    assert plan['runtime']['cachedBytes'] == cached
    assert plan['runtime']['remainingDownloadBytes'] == 0
    assert plan['runtime']['reserveBytes'] == catalog.EXTRA_BYTES - cached
    assert plan['runtime']['longTermBytes'] == catalog.EXTRA_BYTES
    assert plan['totals']['newDownloadBytes'] == weight.size
    assert plan['totals']['longTermBytes'] == weight.size + catalog.EXTRA_BYTES
    assert plan['totals']['installPeakBytes'] == weight.size + catalog.EXTRA_BYTES - cached
    assert plan['totals']['cachedBytes'] == cached


def test_moss_space_plan_partial_runtime_cache_counts_remaining_archives(tmp_path, monkeypatch):
    import json

    from opendirector.local_h3 import modelscope

    portable, extractor, msvc = _small_runtime(monkeypatch)
    chunk = 1024 * 1024
    monkeypatch.setattr(modelscope, 'CHUNK_BYTES', chunk)
    installer = MossInstaller(tmp_path)
    runtime_dir = installer.layout.root / 'runtime'
    part = runtime_dir / (portable.filename + '.part')
    runtime_dir.mkdir(parents=True)
    with part.open('wb') as handle:
        handle.truncate(portable.size)
    part.with_name(part.name + '.json').write_text(json.dumps({
        'size': portable.size, 'sha256': portable.sha256,
        'done': [[0, 0, chunk - 1]]}), encoding='utf-8')
    weight = catalog.Artifact('weight', 100, hashlib.sha256(b'w' * 100).hexdigest())
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: 100 * 1024 * 1024)
    plan = installer.space_plan([weight], capabilities=['t2i'])
    remaining_runtime = portable.size - chunk + extractor.size + msvc.size
    assert plan['runtime']['state'] == 'partial'
    assert plan['runtime']['cachedBytes'] == chunk
    assert plan['runtime']['remainingDownloadBytes'] == remaining_runtime
    assert plan['runtime']['reserveBytes'] == catalog.EXTRA_BYTES - chunk
    assert plan['totals']['newDownloadBytes'] == weight.size + remaining_runtime
    assert plan['totals']['installPeakBytes'] == weight.size + catalog.EXTRA_BYTES - chunk
    assert plan['totals']['longTermBytes'] == weight.size + catalog.EXTRA_BYTES


def test_moss_space_plan_runtime_ready_uses_actual_environment_occupancy(tmp_path, monkeypatch):
    installer = MossInstaller(tmp_path)
    ready_dir = installer.layout.root / 'runtime' / f'portable-{catalog.COMFYUI_VERSION}'
    ready_dir.mkdir(parents=True)
    (ready_dir / 'marker.bin').write_bytes(b'x' * 128)
    monkeypatch.setattr(installer, 'runtime_ready', lambda: True)
    weight = catalog.Artifact('weight', 100, hashlib.sha256(b'w' * 100).hexdigest())
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: 100 * 1024 * 1024)
    plan = installer.space_plan([weight], capabilities=['t2i'])
    assert plan['runtime'] == {
        'ready': True, 'state': 'ready', 'cachedBytes': 128,
        'remainingDownloadBytes': 0, 'reserveBytes': 0, 'longTermBytes': 128,
    }
    assert plan['totals']['newDownloadBytes'] == weight.size
    assert plan['totals']['installPeakBytes'] == weight.size
    assert plan['totals']['longTermBytes'] == weight.size + 128


def test_moss_space_plan_deducts_verified_weight_cache(tmp_path, monkeypatch):
    portable, extractor, msvc = _small_runtime(monkeypatch)
    installer = MossInstaller(tmp_path)
    weight = catalog.Artifact('cached', 100, hashlib.sha256(b'w' * 100).hexdigest())
    models = installer.layout.models
    (models / 'cached').parent.mkdir(parents=True, exist_ok=True)
    (models / weight.path).write_bytes(b'w' * 100)
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: 100 * 1024 * 1024)
    plan = installer.space_plan([weight], capabilities=['t2i'])
    runtime_download = portable.size + extractor.size + msvc.size
    assert weight.path in plan['verifiedArtifacts']
    assert plan['totals']['cachedBytes'] == weight.size
    assert plan['totals']['newDownloadBytes'] == runtime_download
    assert plan['totals']['longTermBytes'] == weight.size + catalog.EXTRA_BYTES
    assert plan['volumes'][0]['newDownloadBytes'] == runtime_download
    assert plan['volumes'][0]['longTermBytes'] == weight.size + catalog.EXTRA_BYTES


def test_moss_space_plan_low_space_split_volumes_reports_deficit(tmp_path, monkeypatch):
    from opendirector.local_h3 import hardware

    portable, extractor, msvc = _small_runtime(monkeypatch)
    installer = MossInstaller(tmp_path)
    models = installer.layout.models
    monkeypatch.setattr(MossInstaller, 'platform_ok', True)
    monkeypatch.setattr(local_hardware, 'existing_parent', lambda path: SimpleNamespace(
        stat=lambda: SimpleNamespace(st_dev=2 if path == models else 1)))
    free_root = 100 * 1024 * 1024
    free_models = 50
    monkeypatch.setattr(local_hardware, 'disk_free_bytes',
                        lambda path: free_models if path == models else free_root)
    monkeypatch.setattr(hardware, 'volume_label',
                        lambda path: 'D:' if path == models else 'C:')
    weight = catalog.Artifact('weight', 100, hashlib.sha256(b'w' * 100).hexdigest())
    monkeypatch.setattr(installer, 'model_files', lambda *args, **kwargs: [weight])
    runtime_download = portable.size + extractor.size + msvc.size
    plan = installer.space_plan([weight], capabilities=['t2i'])
    root_volume, models_volume = plan['volumes']
    assert root_volume['volume'] == 'C:' and models_volume['volume'] == 'D:'
    assert root_volume['newDownloadBytes'] == runtime_download
    assert root_volume['installPeakBytes'] == catalog.EXTRA_BYTES
    assert root_volume['deficitBytes'] == 0
    assert models_volume['newDownloadBytes'] == weight.size
    assert models_volume['installPeakBytes'] == weight.size
    assert models_volume['deficitBytes'] == weight.size - free_models
    assert plan['totals']['deficitBytes'] == weight.size - free_models
    assert plan['ok'] is False
    with pytest.raises(LocalH3Error) as raised:
        installer.install(accept_license=True)
    assert raised.value.code == 'local_h3_space'
    assert raised.value.params['volume'] == 'D:'
    assert raised.value.params['requiredBytes'] == weight.size
    assert raised.value.params['freeBytes'] == free_models


def test_moss_space_plan_accelerated_toggle_and_api_shape(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from opendirector_api.local_models import local_model_routes

    portable, extractor, msvc = _small_runtime(monkeypatch)
    installer = MossInstaller(tmp_path)
    base = catalog.Artifact('base', 100, hashlib.sha256(b'b' * 100).hexdigest())
    lora = catalog.Artifact('lora', 25, hashlib.sha256(b'l' * 25).hexdigest())

    def model_files(capabilities=None, reference=False):
        return [base, lora] if capabilities and 'accelerated' in capabilities else [base]

    monkeypatch.setattr(installer, 'model_files', model_files)
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: 100 * 1024 * 1024)
    windows = SimpleNamespace(manager=SimpleNamespace(installer=installer))

    class Engines:
        @staticmethod
        def resolve(recipe_id):
            return windows, None

    app = FastAPI()
    app.include_router(local_model_routes(None, Engines(), windows))
    runtime_download = portable.size + extractor.size + msvc.size
    with TestClient(app) as client:
        plain = client.get('/api/local-models/recipes/moss-image-sft-comfyui/space',
                           params={'accelerated': 'false'})
        accelerated = client.get('/api/local-models/recipes/moss-image-sft-comfyui/space',
                                 params={'accelerated': 'true'})
    assert plain.status_code == accelerated.status_code == 200
    plain_plan = plain.json()
    accelerated_plan = accelerated.json()
    for plan in (plain_plan, accelerated_plan):
        assert set(plan) >= {
            'capabilities', 'installedCapabilities', 'verifiedArtifacts', 'runtime',
            'volumes', 'totals', 'ok',
        }
        assert set(plan['runtime']) == {
            'ready', 'state', 'cachedBytes', 'remainingDownloadBytes',
            'reserveBytes', 'longTermBytes',
        }
        assert set(plan['volumes'][0]) == {
            'volume', 'freeBytes', 'newDownloadBytes', 'longTermBytes',
            'installPeakBytes', 'cachedBytes', 'deficitBytes',
        }
        assert set(plan['totals']) == {
            'newDownloadBytes', 'longTermBytes', 'installPeakBytes',
            'cachedBytes', 'deficitBytes',
        }
        assert plan['ok'] is True
    assert plain_plan['capabilities'] == ['t2i']
    assert accelerated_plan['capabilities'] == ['t2i', 'accelerated']
    assert plain_plan['totals']['newDownloadBytes'] == base.size + runtime_download
    assert accelerated_plan['totals']['newDownloadBytes'] == base.size + lora.size + runtime_download
    assert accelerated_plan['totals']['longTermBytes'] == base.size + lora.size + catalog.EXTRA_BYTES
    assert plain_plan['totals']['longTermBytes'] == base.size + catalog.EXTRA_BYTES


def test_moss_space_plan_keeps_installed_lora_weights_in_long_term_usage(tmp_path, monkeypatch):
    import json

    portable, extractor, msvc = _small_runtime(monkeypatch)
    installer = MossInstaller(tmp_path)
    weight = catalog.Artifact('base', 100, hashlib.sha256(b'b' * 100).hexdigest())
    lora = catalog.Artifact('lora', 25, hashlib.sha256(b'l' * 25).hexdigest())
    monkeypatch.setattr(moss, 'LORA', lora)
    monkeypatch.setattr(installer, 'model_files', lambda capabilities=None, reference=False: (
        [weight, lora] if capabilities and 'accelerated' in capabilities else [weight]))
    models = installer.layout.models
    models.mkdir(parents=True)
    (models / weight.path).write_bytes(b'b' * weight.size)
    (models / lora.path).write_bytes(b'l' * lora.size)
    installer.layout.state.write_text(json.dumps({
        'enabledCapabilities': ['accelerated', 't2i'],
        'memoryProfile': 'int8',
    }), encoding='utf-8')
    monkeypatch.setattr(installer, 'runtime_ready', lambda: True)
    monkeypatch.setattr(local_hardware, 'disk_free_bytes', lambda _: 100 * 1024 * 1024)
    plan = installer.space_plan([weight], capabilities=['t2i'])
    assert plan['installedCapabilities'] == ['t2i', 'accelerated']
    assert plan['totals']['newDownloadBytes'] == 0
    assert plan['totals']['longTermBytes'] == weight.size + lora.size
    assert plan['volumes'][0]['cachedBytes'] == weight.size

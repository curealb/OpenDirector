import asyncio
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
from opendirector import local_hardware
from opendirector.domain.projects import ProjectError
from opendirector.domain.providers.local_models import load_catalog
from opendirector.infrastructure import local_inference, local_model_worker
from opendirector.infrastructure.cuda_inference import MODEL, CudaInferenceBackend, inference_backend
from opendirector.infrastructure.local_inference import LocalInferenceBackend
from opendirector.infrastructure.local_model_worker import DownloadProgress
from opendirector.local_h3 import hardware, supervisor
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.manager import LocalH3Manager

pytestmark = pytest.mark.cpu


@pytest.fixture(autouse=True)
def isolated_localappdata(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'appdata'))
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))


# Local hardware

def test_discrete_gpus_keep_their_own_identity_and_memory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    stdout = 'GPU-A, Small, 8151, 580.1\nGPU-B, Large, 24576, 590.2\n'
    query = Mock(return_value=subprocess.CompletedProcess(['nvidia-smi'], 0, stdout))
    monkeypatch.setattr(subprocess, 'run', query)
    host = local_hardware.Host(system='Windows', arch='AMD64', memory_bytes=32 << 30)
    monkeypatch.setattr(local_hardware, 'host', lambda: host)
    assert local_hardware.nvidia_gpus() == (
        local_hardware.NvidiaGpu(uuid='GPU-A', name='Small', vram_mb=8151, driver='580.1'),
        local_hardware.NvidiaGpu(uuid='GPU-B', name='Large', vram_mb=24576, driver='590.2'),
    )
    assert '--query-gpu=uuid,name,memory.total,driver_version' in query.call_args.args[0]
    detected = hardware.checks(['t2v'], tmp_path)['detected']
    assert detected['gpu'] == 'Large'
    assert detected['driver'] == '590.2'
    assert detected['vramMb'] == 24576
    assert supervisor.low_vram_args() == []


def test_distinguish_empty_inventory_from_invalid_output():
    for output, expected in [('', ()), ('GPU-A, GPU, N/A, 590', None), ('invalid', None)]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_distinguish_empty_inventory_from_invalid_output(monkeypatch, output, expected)


def check_distinguish_empty_inventory_from_invalid_output(
    monkeypatch: pytest.MonkeyPatch, output: str, expected: tuple[local_hardware.NvidiaGpu, ...] | None,
) -> None:
    monkeypatch.setattr(subprocess, 'run', lambda args, **kwargs: subprocess.CompletedProcess(args, 0, output))
    assert local_hardware.nvidia_gpus() == expected


def test_probe_failures_are_unknown():
    for failure in [FileNotFoundError(), subprocess.TimeoutExpired('probe', 10),
                                         subprocess.CalledProcessError(1, 'probe')]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(subprocess, 'run', Mock(side_effect=failure))
            assert local_hardware.nvidia_gpus() is None


def test_apple_unified_memory_reaches_device_response(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(local_hardware.platform, 'system', lambda: 'Darwin')
    monkeypatch.setattr(local_hardware.platform, 'machine', lambda: 'arm64')
    monkeypatch.setattr(local_hardware.platform, 'mac_ver', lambda: ('15.0', (), 'arm64'))
    monkeypatch.setattr(subprocess, 'check_output', lambda *args, **kwargs: b'34359738368\n')
    device = LocalInferenceBackend(tmp_path).device()
    assert device['memoryBytes'] == 32 << 30
    assert device['arch'] == 'arm64'
    assert device['platform'] == 'Darwin'


def test_h3_checks_the_install_volume(tmp_path_factory):
    for has_install_dir in [True, False]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            check_h3_checks_the_install_volume(monkeypatch, tmp_path, has_install_dir)


def check_h3_checks_the_install_volume(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, has_install_dir: bool) -> None:
    volume = tmp_path / 'volume'
    volume.mkdir()
    target = volume / 'new' / 'models'
    if has_install_dir:
        target.mkdir(parents=True)
    disk_usage = Mock(wraps=shutil.disk_usage)
    monkeypatch.setattr(shutil, 'disk_usage', disk_usage)
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
    report = LocalH3Manager(target).hardware(['t2v'])
    disk_usage.assert_called_once_with((target if has_install_dir else volume).resolve())
    assert report['detected']['diskFreeBytes'] > 0
    assert target.exists() is has_install_dir


def test_windows_arm_does_not_pass_x64_check(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    host = local_hardware.Host(system='Windows', arch='ARM64', memory_bytes=32 << 30)
    monkeypatch.setattr(local_hardware, 'host', lambda: host)
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
    rows = hardware.checks(['t2v'], tmp_path)['checks']
    os_check = next(row for row in rows if row['id'] == 'os')
    assert not os_check['ok']
    assert os_check['detected'] == 'Windows ARM64'


def test_h3_install_and_start_require_windows_x64(tmp_path_factory):
    for arch, supported in [('AMD64', True), ('x86_64', True), ('ARM64', False)]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            check_h3_install_and_start_require_windows_x64(monkeypatch, tmp_path, arch, supported)


def check_h3_install_and_start_require_windows_x64(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, arch: str, supported: bool,
) -> None:
    monkeypatch.setattr(platform, 'system', lambda: 'Windows')
    monkeypatch.setattr(platform, 'machine', lambda: arch)
    root = tmp_path / 'h3'
    manager = LocalH3Manager(root)
    assert manager.installer.status().platform_ok is supported
    with pytest.raises(LocalH3Error) as install:
        manager.installer.install(accept_license=False)
    assert install.value.code == ('local_h3_license' if supported else 'local_h3_platform')
    with pytest.raises(LocalH3Error) as start:
        manager.start()
    assert start.value.code == ('local_h3_not_installed' if supported else 'local_h3_platform')
    assert not root.exists()


def test_linux_memory_uses_physical_pages():
    for pages, expected in [(16435131, 67318296576), (-1, None)]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_linux_memory_uses_physical_pages(monkeypatch, pages, expected)


def check_linux_memory_uses_physical_pages(monkeypatch, pages, expected):
    monkeypatch.setattr(platform, 'system', lambda: 'Linux')
    monkeypatch.setattr(local_hardware.os, 'sysconf',
                        {'SC_PHYS_PAGES': pages, 'SC_PAGE_SIZE': 4096}.__getitem__, raising=False)
    assert local_hardware.host().memory_bytes == expected


def test_linux_cuda_uses_selected_gpu_and_managed_runtime(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_linux_cuda_uses_selected_gpu_and_managed_runtime(tmp_path, monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_cuda_launch_is_authenticated_loopback_and_rejects_other_snapshots(tmp_path, monkeypatch)


def check_linux_cuda_uses_selected_gpu_and_managed_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    monkeypatch.setattr(platform, 'system', lambda: 'Linux')
    monkeypatch.setattr(local_hardware, 'host', lambda: local_hardware.Host(
        system='Linux', arch='x86_64', memory_bytes=64 << 30))
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: (
        local_hardware.NvidiaGpu(uuid='A', name='Small', vram_mb=8192, driver='580'),
        local_hardware.NvidiaGpu(uuid='B', name='3090', vram_mb=24576, driver='610')))
    backend = inference_backend(tmp_path)
    assert backend.runtime == backend.root / backend.catalog['runtime']['id']
    device = backend.device()
    assert device['supported'] and device['gpuName'] == '3090' and device['vramBytes'] == 24 << 30
    assert backend.environment()['CUDA_VISIBLE_DEVICES'] == 'B'
    assert backend.cleanup_python is None
    key = MODEL, next(r['revision'] for r in backend.catalog['models'] if r['modelId'] == MODEL)
    assert not backend.cached_weights({key})[key][2]
    probe = Mock(return_value=b'10000')
    monkeypatch.setattr(subprocess, 'check_output', probe)
    with pytest.raises(ProjectError) as caught:
        backend.check_gpu_memory()
    assert caught.value.code == 'local_cuda_memory'
    assert probe.call_args.args[0][2] == 'B'
    probe.return_value = b'24000'
    backend.check_gpu_memory()


def check_cuda_launch_is_authenticated_loopback_and_rejects_other_snapshots(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    backend = CudaInferenceBackend(tmp_path)
    recipe = next(item for item in backend.catalog['models'] if item['modelId'] == MODEL)
    spawn = AsyncMock()
    monkeypatch.setattr(backend, 'spawn_worker', spawn)
    monkeypatch.setattr(backend, 'inspect_weights', lambda item: (item['downloadBytes'], True))
    monkeypatch.setattr(backend, 'check_gpu_memory', lambda: None)
    with pytest.raises(ProjectError) as caught:
        asyncio.run(backend.launch(recipe, str(tmp_path / 'wrong')))
    assert caught.value.code == 'local_cuda_weights'
    spawn.assert_not_called()
    asyncio.run(backend.launch(recipe, str(backend.snapshot_directory(recipe))))
    _, args, env, port, token = spawn.await_args.args
    assert args[args.index('--host') + 1] == '127.0.0.1'
    assert args[args.index('--served-model-name') + 1] == MODEL
    assert args[args.index('--port') + 1] == str(port)
    assert env['VLLM_API_KEY'] == token and token not in args
    import json
    offload = json.loads(args[args.index('--diffusion-offload-config') + 1])
    assert offload['mode'] == 'layer' and offload['components'] == ['dit', 'text_encoder']
    assert offload['layer_options']['dit']['weight_transfer'] == 'rank-local'
    assert spawn.await_args.kwargs['image_adapter'] == {
        'id': 'lvladikov-4step-r64', 'sampling': {'num_inference_steps': 4, 'guidance_scale': 1.0, 'flow_shift': 5.0}}


def test_cuda_uses_model_specific_weights_and_entrypoint(tmp_path_factory):
    for source in load_catalog()['models']:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            check_cuda_uses_model_specific_weights_and_entrypoint(tmp_path, monkeypatch, source)


def check_cuda_uses_model_specific_weights_and_entrypoint(tmp_path, monkeypatch, source):
    import asyncio
    from unittest.mock import AsyncMock

    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    backend = CudaInferenceBackend(tmp_path)
    candidates = [r for r in backend.catalog['models'] if r['backend'] == 'cuda'
                  and all(r[key] == source[key] for key in ('modelId', 'kind', 'operation'))
                  and (not source.get('referenceAudio') or r.get('referenceAudio'))]
    assert candidates, f"Missing Linux CUDA coverage for {source['modelId']} ({source['operation']})"
    recipe = candidates[0]
    assert recipe['id'] != source['id']
    with pytest.raises(ProjectError, match='版本'):
        asyncio.run(backend.download(recipe, 'wrong-revision', lambda _: None))
    spawn = AsyncMock()
    monkeypatch.setattr(backend, 'spawn_worker', spawn)
    monkeypatch.setattr(backend, 'inspect_weights', lambda item: (item.get('downloadBytes', 0), True))
    monkeypatch.setattr(backend, 'check_gpu_memory', lambda *args: None)
    for dep in recipe.get('dependencies', []):
        backend.snapshot_directory(dep).mkdir(parents=True)
    snapshot = backend.snapshot_directory(recipe)
    snapshot.mkdir(parents=True)
    for item in (recipe, *recipe.get('dependencies', [])):
        for name in item.get('requiredFiles', []):
            (backend.snapshot_directory(item) / name).write_bytes(b'fixture')
    asyncio.run(backend.launch(recipe, str(snapshot)))
    _, args, env, _, token, *_ = spawn.await_args.args
    assert args[0] == str(backend.runtime / 'bin/python')
    assert args[args.index('--served-model-name') + 1] == source['modelId']
    assert env['VLLM_API_KEY'] == token and 'VLLM_METAL_BACKEND' not in env
    if source['kind'] == 'image':
        assert '--diffusion-offload-config' in args
        assert spawn.await_args.kwargs['image_adapter']['id'] == source['optionalAdapter']['id']
    else:
        assert '--diffusion-offload-config' not in args
        assert ('--omni' in args) == (recipe['operation'] in ('tts', 'music'))
        if source['id'] == 'breeze-tts-2':
            assert Path(args[3]).parts[-2:] == ('local_breeze', 'serve.py')
            assert 'TORCHDYNAMO_DISABLE' not in env
            assert '--deploy-config' not in args and '--gpu-memory-utilization' not in args
        elif recipe['operation'] in ('tts', 'music'):
            import json
            dep, = recipe['dependencies']
            overrides = json.loads(args[args.index('--hf-overrides') + 1])
            assert overrides[dep['configKey']] == str(backend.snapshot_directory(dep))
        if recipe['operation'] == 'music':
            assert recipe['setup'] == 'cuda'
            assert '--deploy-config' not in args and '--gpu-memory-utilization' not in args


def test_cuda_music_requires_both_pinned_snapshots(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    backend = CudaInferenceBackend(tmp_path)
    music, = [r for r in backend.catalog['models'] if r['modelId'] == 'm-a-p/YuE2-3B']
    vae, = music['dependencies']
    for artifact in (music, vae):
        path = backend.snapshot_directory(artifact)
        path.mkdir(parents=True)
        for name in artifact['requiredFiles']:
            (path / name).write_bytes(b'fixture')
    snapshot, revision = asyncio.run(backend.download(music, None, lambda _: None))
    assert (snapshot, revision) == (str(backend.snapshot_directory(music)), music['revision'])
    for artifact, name in [(vae, 'model.safetensors'), (music, 'qwen.tiktoken')]:
        file = backend.snapshot_directory(artifact) / name
        file.write_bytes(b'')
        with pytest.raises(ProjectError) as error:
            backend.verify_weights(music)
        assert error.value.code == 'local_cuda_weights'
        file.write_bytes(b'fixture')


def test_memory_usage_follows_bound_uuid_even_if_order_changes(tmp_path_factory):
    for used, expected in [('0', 0), ('7309', 7309 << 20), ('N/A', None), ('24577', None)]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            backend = LocalInferenceBackend(tmp_path)
            backend.gpu = local_hardware.NvidiaGpu(uuid='B', name='3090', vram_mb=24576, driver='610')
            query = Mock(return_value=subprocess.CompletedProcess(
                [], 0, f'B, 3090, 24576, 610, {used}\nA, Other, 49152, 610, 140\n'))
            monkeypatch.setattr(subprocess, 'run', query)
            assert backend.memory_usage({'platform': 'Linux'}) == {
                'gpuName': '3090', 'totalBytes': 24 << 30, 'usedBytes': expected}
            assert 'memory.used' in query.call_args.args[0][1]
            query.return_value.stdout = 'A, Other, 49152, 610, 140\n'
            assert backend.memory_usage({'platform': 'Linux'}) is None


def test_windows_usage_respects_cuda_visibility_and_probe_failure(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_windows_usage_respects_cuda_visibility_and_probe_failure(monkeypatch, tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_cuda_deploy_and_meter_respect_device_visibility(monkeypatch, tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_cuda_mirror_does_not_inherit_hub_login(tmp_path, monkeypatch)


def check_windows_usage_respects_cuda_visibility_and_probe_failure(monkeypatch, tmp_path):
    backend = LocalInferenceBackend(tmp_path)
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '1')
    query = Mock(return_value=subprocess.CompletedProcess(
        [], 0, 'A, Large, 24576, 610, 123\nB, Small, 8192, 610, 8192\n'))
    monkeypatch.setattr(subprocess, 'run', query)
    assert backend.memory_usage({'platform': 'Windows'}) == {
        'gpuName': 'Small', 'totalBytes': 8 << 30, 'usedBytes': 8 << 30}
    query.side_effect = subprocess.TimeoutExpired('nvidia-smi', 2)
    assert backend.memory_usage({'platform': 'Windows'}) is None


def test_unified_memory_uses_physical_compressor_pages_and_host_page_size(monkeypatch, tmp_path):
    backend = LocalInferenceBackend(tmp_path)
    query = Mock(return_value='Mach Virtual Memory Statistics: (page size of 16384 bytes)\n'
                 'Anonymous pages: 100.\nPages wired down: 23.\nPages occupied by compressor: 5.\n'
                 'Pages stored in compressor: 900.\nFile-backed pages: 100.\n')
    monkeypatch.setattr(subprocess, 'check_output', query)
    device = {'platform': 'Darwin', 'arch': 'arm64', 'memoryBytes': 32 << 30}
    assert backend.memory_usage(device) == {
        'gpuName': None, 'totalBytes': 32 << 30, 'usedBytes': 128 * 16384}
    query.return_value = 'Pages free: 123.'
    assert backend.memory_usage(device)['usedBytes'] is None


def check_cuda_deploy_and_meter_respect_device_visibility(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    devices = (local_hardware.NvidiaGpu(uuid='A', name='Hidden', vram_mb=49152, driver='610'),
               local_hardware.NvidiaGpu(uuid='B', name='Visible', vram_mb=24576, driver='610', used_mb=7))
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda **kwargs: devices)
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '1')
    backend = CudaInferenceBackend(tmp_path)
    assert backend.environment()['CUDA_VISIBLE_DEVICES'] == 'B'
    assert backend.memory_usage({'platform': 'Linux'})['gpuName'] == 'Visible'
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '')
    assert CudaInferenceBackend(tmp_path).gpu is None


def check_cuda_mirror_does_not_inherit_hub_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    monkeypatch.setenv('HF_ENDPOINT', 'https://mirror.example')
    monkeypatch.setenv('HF_HUB_DISABLE_IMPLICIT_TOKEN', '0')
    monkeypatch.setenv('HF_TOKEN', 'example')
    backend = CudaInferenceBackend(tmp_path)
    env = backend.environment()
    assert env['HF_ENDPOINT'] == 'https://mirror.example'
    assert env['HF_HUB_DISABLE_IMPLICIT_TOKEN'] == '1'
    assert 'HF_TOKEN' not in env
    monkeypatch.setenv('HF_ENDPOINT', 'https://huggingface.co/')
    assert backend.environment()['HF_HUB_DISABLE_IMPLICIT_TOKEN'] == '0'


def test_metal_uses_managed_interpreter_for_every_recipe(tmp_path_factory):
    for recipe in load_catalog()['models']:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            check_metal_uses_managed_interpreter_for_every_recipe(tmp_path, monkeypatch, recipe)


def check_metal_uses_managed_interpreter_for_every_recipe(tmp_path, monkeypatch, recipe):
    import asyncio
    from unittest.mock import AsyncMock

    monkeypatch.setenv('OPENDIRECTOR_OMNI_PYTHON', '/external/bin/python')
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hub'))
    backend = LocalInferenceBackend(tmp_path)
    spawn = AsyncMock()
    monkeypatch.setattr(backend, 'spawn_worker', spawn)
    for artifact in (recipe, *recipe.get('dependencies', [])):
        folder = backend.snapshot_directory(artifact)
        folder.mkdir(parents=True)
        for name in artifact.get('requiredFiles', []):
            (folder / name).write_bytes(b'fixture')
    asyncio.run(backend.launch({**recipe, 'accelerated': False}, backend.snapshot_directory(recipe)))
    _, args, env, *_ = spawn.await_args.args
    assert args[0] == str(backend.root / load_catalog()['runtime']['id'] / 'bin/python')
    assert 'PYTHONPATH' not in env and 'VIRTUAL_ENV' not in env


# Local model progress

def test_cached_and_reconstructed_bytes_are_separate_from_network_rate():
    now = [0.0]
    progress = DownloadProgress({'main': (1000, 400), 'codec': (500, 0)}, clock=lambda: now[0])
    assert progress.snapshot()['completedBytes'] == 400
    assert progress.snapshot()['bytesPerSecond'] is None
    progress.update('main', 'reconstruct', 100)
    now[0] = 2
    assert progress.snapshot()['bytesPerSecond'] == 0
    progress.update('main', 'transfer', 50)
    now[0] = 3
    value = progress.snapshot()
    assert value['completedBytes'] == 500 and value['totalBytes'] == 1500
    assert value['bytesPerSecond'] == pytest.approx(16.7)
    progress.select('codec', 'downloading_dependency')
    progress.update('codec', 'reconstruct', 300)
    progress.update('codec', 'transfer', 150)
    now[0] = 4
    value = progress.snapshot()
    assert value['completedBytes'] == 800 and value['artifact'] == 'codec'
    assert value['bytesPerSecond'] == 50
    now[0] = 12
    assert progress.snapshot()['bytesPerSecond'] == 0
    progress.finish('main')
    progress.finish('codec')
    assert progress.snapshot()['completedBytes'] == 1500


def test_parallel_reconstruction_cannot_exceed_the_artifact_size():
    progress = DownloadProgress({'main': (1000, 200)})
    progress.update('main', 'reconstruct', 1200)
    assert progress.snapshot()['completedBytes'] == 1000
    progress.update('main', 'reconstruct', 500)
    assert progress.snapshot()['completedBytes'] == 1000


# Local model space

GIB = local_inference.GIB


def test_device_reports_each_destination_filesystem_before_directories_exist(tmp_path_factory):
    for symlink in [False, True]:
        for runtime_gib, weights_gib in [(80, 2), (2, 80)]:
            with pytest.MonkeyPatch.context() as monkeypatch:
                tmp_path = tmp_path_factory.mktemp('case')
                check_device_reports_each_destination_filesystem_before_directories_exist(tmp_path, monkeypatch, runtime_gib, weights_gib, symlink)


def check_device_reports_each_destination_filesystem_before_directories_exist(
        tmp_path, monkeypatch, runtime_gib, weights_gib, symlink):
    runtime_mount, weights_mount = tmp_path / 'runtime-volume', tmp_path / 'weights-volume'
    runtime_mount.mkdir()
    weights_mount.mkdir()
    cache_parent = weights_mount
    if symlink:
        cache_parent = tmp_path / 'cache-link'
        cache_parent.symlink_to(weights_mount, target_is_directory=True)
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(runtime_mount / 'app/local-inference'))
    monkeypatch.setenv('HF_HUB_CACHE', str(cache_parent / 'hf/cold/hub'))
    queried = []

    def usage(path):
        queried.append(path)
        return SimpleNamespace(free={runtime_mount: runtime_gib * GIB, weights_mount: weights_gib * GIB}[path])

    monkeypatch.setattr(shutil, 'disk_usage', usage)
    backend = local_inference.LocalInferenceBackend(tmp_path)
    device = backend.device()
    assert device['runtimeFreeBytes'] == runtime_gib * GIB
    assert device['weightsFreeBytes'] == weights_gib * GIB
    assert 'freeBytes' not in device
    assert queried == [runtime_mount, weights_mount]
    assert not backend.runtime.exists() and not backend.cache.exists()


@pytest.mark.skipif(sys.platform != 'darwin', reason='Uses a mounted macOS APFS disk image')
def test_cold_hf_cache_on_independent_mount_checks_the_actual_weight_volume(
        tmp_path, monkeypatch, record_testsuite_property):
    image, mount = tmp_path / 'weights.sparseimage', tmp_path / 'weights-volume'
    mount.mkdir()
    subprocess.run(['hdiutil', 'create', '-size', '2g', '-type', 'SPARSE', '-fs', 'APFS',
                    '-volname', 'OpenDirector-HF-test', '-quiet', str(image)],
                   check=True, capture_output=True, timeout=60)
    attached = False
    try:
        subprocess.run(['hdiutil', 'attach', '-nobrowse', '-mountpoint', str(mount), '-quiet', str(image)],
                       check=True, capture_output=True, timeout=30)
        attached = True
        assert mount.stat().st_dev != tmp_path.stat().st_dev
        monkeypatch.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(tmp_path / 'app/local-inference'))
        monkeypatch.setenv('HF_HUB_CACHE', str(mount / 'hf/cold/hub'))
        backend = local_inference.LocalInferenceBackend(tmp_path)
        before = backend.device()
        assert before['runtimeFreeBytes'] > 6 * GIB
        assert before['weightsFreeBytes'] < 3 * GIB
        assert not backend.cache.exists()
        record_testsuite_property('hfVolume.runtimeFreeBytes', before['runtimeFreeBytes'])
        record_testsuite_property('hfVolume.weightsFreeBytes', before['weightsFreeBytes'])
        record_testsuite_property('hfVolume.distinctFilesystems', True)
        record_testsuite_property('hfVolume.cacheInitiallyAbsent', True)

        hub, tqdm = ModuleType('huggingface_hub'), ModuleType('tqdm.auto')
        hub.HfApi = lambda: SimpleNamespace(model_info=lambda *args, **kwargs:
            SimpleNamespace(sha='a' * 40, siblings=[SimpleNamespace(size=3 * GIB, rfilename='weights.bin')]))
        hub.try_to_load_from_cache = lambda *args, **kwargs: None

        def forbidden_download(*args, **kwargs):
            pytest.fail('Model bytes were downloaded despite insufficient space on the weight volume')

        hub.snapshot_download = forbidden_download
        tqdm.tqdm = type('Progress', (), {})
        monkeypatch.setitem(sys.modules, 'huggingface_hub', hub)
        monkeypatch.setitem(sys.modules, 'tqdm.auto', tqdm)
        messages = []
        monkeypatch.setattr(local_model_worker, 'emit', lambda **value: messages.append(value))
        with pytest.raises(SystemExit) as error:
            local_model_worker.download('fixture/model', 'a' * 40)
        assert error.value.code == 1
        assert messages[-1] == {'errorCode': 'local_model_disk'}
        assert not list(backend.cache.rglob('*.bin'))
        record_testsuite_property('hfVolume.weightDownloadRejectedBeforePayload', True)

        monkeypatch.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(mount / 'runtime-manager'))
        monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'main-disk/hub'))
        monkeypatch.delenv('OPENDIRECTOR_OMNI_PYTHON', raising=False)
        runtime_backend = local_inference.LocalInferenceBackend(tmp_path)
        space = runtime_backend.disk_space()
        assert space['runtimeFreeBytes'] < 6 * GIB < space['weightsFreeBytes']
        monkeypatch.setattr(runtime_backend, 'device', lambda: {'supported': True})
        spec = load_catalog()['runtime']
        monkeypatch.setattr(local_inference, 'version', lambda package: spec['uvVersion'])

        async def forbidden_install(*args, **kwargs):
            pytest.fail('Runtime installation started despite insufficient space on its volume')

        monkeypatch.setattr(runtime_backend, '_run', forbidden_install)
        with pytest.raises(ProjectError) as error:
            asyncio.run(runtime_backend.prepare(spec))
        assert error.value.code == 'local_model_disk'
        record_testsuite_property('hfVolume.runtimeInstallRejectedBeforeInstaller', True)
    finally:
        if attached:
            subprocess.run(['hdiutil', 'detach', '-quiet', str(mount)],
                           check=True, capture_output=True, timeout=30)

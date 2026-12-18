import platform
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from opendirector import local_hardware
from opendirector.domain.providers.local_models import load_catalog
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.cuda_inference import MODEL, CudaInferenceBackend, inference_backend
from opendirector.infrastructure.local_inference import LocalInferenceBackend
from opendirector.local_h3 import hardware, supervisor
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.manager import LocalH3Manager

pytestmark = pytest.mark.cpu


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


@pytest.mark.parametrize('output,expected', [('', ()), ('GPU-A, GPU, N/A, 590', None), ('invalid', None)])
def test_distinguish_empty_inventory_from_invalid_output(
    monkeypatch: pytest.MonkeyPatch, output: str, expected: tuple[local_hardware.NvidiaGpu, ...] | None,
) -> None:
    monkeypatch.setattr(subprocess, 'run', lambda args, **kwargs: subprocess.CompletedProcess(args, 0, output))
    assert local_hardware.nvidia_gpus() == expected


@pytest.mark.parametrize('failure', [FileNotFoundError(), subprocess.TimeoutExpired('probe', 10),
                                     subprocess.CalledProcessError(1, 'probe')])
def test_probe_failures_are_unknown(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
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


@pytest.mark.parametrize('has_install_dir', [True, False])
def test_h3_checks_the_install_volume(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, has_install_dir: bool) -> None:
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


@pytest.mark.parametrize('arch, supported', [('AMD64', True), ('x86_64', True), ('ARM64', False)])
def test_h3_install_and_start_require_windows_x64(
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


@pytest.mark.parametrize('pages, expected', [(16435131, 67318296576), (-1, None)])
def test_linux_memory_uses_physical_pages(monkeypatch, pages, expected):
    monkeypatch.setattr(platform, 'system', lambda: 'Linux')
    monkeypatch.setattr(local_hardware.os, 'sysconf',
                        {'SC_PHYS_PAGES': pages, 'SC_PAGE_SIZE': 4096}.__getitem__, raising=False)
    assert local_hardware.host().memory_bytes == expected


def test_linux_cuda_uses_selected_gpu_and_managed_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_cuda_launch_is_authenticated_loopback_and_rejects_other_snapshots(tmp_path, monkeypatch):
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


@pytest.mark.parametrize('source', load_catalog()['models'], ids=lambda item: item['id'])
def test_cuda_uses_model_specific_weights_and_entrypoint(tmp_path, monkeypatch, source):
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


@pytest.mark.parametrize('used,expected', [('0', 0), ('7309', 7309 << 20), ('N/A', None), ('24577', None)])
def test_memory_usage_follows_bound_uuid_even_if_order_changes(monkeypatch, tmp_path, used, expected):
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


def test_windows_usage_respects_cuda_visibility_and_probe_failure(monkeypatch, tmp_path):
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


def test_cuda_deploy_and_meter_respect_device_visibility(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    devices = (local_hardware.NvidiaGpu(uuid='A', name='Hidden', vram_mb=49152, driver='610'),
               local_hardware.NvidiaGpu(uuid='B', name='Visible', vram_mb=24576, driver='610', used_mb=7))
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda **kwargs: devices)
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '1')
    backend = CudaInferenceBackend(tmp_path)
    assert backend.environment()['CUDA_VISIBLE_DEVICES'] == 'B'
    assert backend.memory_usage({'platform': 'Linux'})['gpuName'] == 'Visible'
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '')
    assert CudaInferenceBackend(tmp_path).gpu is None


def test_cuda_mirror_does_not_inherit_hub_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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


@pytest.mark.parametrize('recipe', load_catalog()['models'], ids=lambda item: item['id'])
def test_metal_uses_managed_interpreter_for_every_recipe(tmp_path, monkeypatch, recipe):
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

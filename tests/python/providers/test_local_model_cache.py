import asyncio
import copy
import hashlib
import json
import runpy
from pathlib import Path
import stat
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import pytest

from opendirector.domain.providers.local_models import load_catalog
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import cuda_inference, local_inference, local_model_worker
from opendirector.infrastructure.cuda_inference import CudaInferenceBackend, build_cuda_recipe
from opendirector.infrastructure.local_inference import Progress


pytestmark = pytest.mark.cpu


@pytest.fixture(autouse=True)
def cache_environment(tmp_path, monkeypatch):
    for key in ['HF_HOME', 'HF_HUB_CACHE', 'HUGGINGFACE_HUB_CACHE', 'XDG_CACHE_HOME',
                'OPENDIRECTOR_LOCAL_MODELS_ROOT']:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'home'))


@pytest.mark.parametrize('variables,home,cache', [
    ({}, 'home/.cache/huggingface', 'home/.cache/huggingface/hub'),
    ({'XDG_CACHE_HOME': 'xdg'}, 'xdg/huggingface', 'xdg/huggingface/hub'),
    ({'XDG_CACHE_HOME': 'xdg', 'HF_HOME': 'hf'}, 'hf', 'hf/hub'),
    ({'HF_HOME': 'hf', 'HF_HUB_CACHE': 'hub'}, 'hf', 'hub'),
])
def test_cache_follows_hugging_face_environment(tmp_path, monkeypatch, variables, home, cache):
    for key, value in variables.items():
        monkeypatch.setenv(key, str(tmp_path / value))
    backend = local_inference.LocalInferenceBackend(tmp_path / 'workspace')
    env = backend.environment()
    assert backend.cache == tmp_path / cache
    assert env['HF_HOME'] == str(tmp_path / home)
    assert env['HF_HUB_CACHE'] == str(tmp_path / cache)
    assert env['HF_MODULES_CACHE'] == str(backend.root / 'cache/hf-modules')
    assert backend.runtime == backend.root / backend.catalog['runtime']['id']
    assert env['XDG_CACHE_HOME'] == str(backend.root / 'cache')


def test_existing_shared_cache_symlink_and_permissions_are_preserved(tmp_path, monkeypatch):
    target = tmp_path / 'shared'
    target.mkdir(mode=0o755)
    link = tmp_path / 'hub'
    link.symlink_to(target, target_is_directory=True)
    monkeypatch.setenv('HF_HUB_CACHE', str(link))
    backend = local_inference.LocalInferenceBackend(tmp_path / 'workspace')
    mode = stat.S_IMODE(target.stat().st_mode)
    snapshot = target / 'models--org--model/snapshots/revision'
    snapshot.mkdir(parents=True)
    recipe = {'id': 'image', 'modelId': 'org/model', 'revision': 'revision'}

    async def run(arguments, *, on_progress, **kwargs):
        on_progress({'artifact': recipe['modelId'], 'snapshot': str(snapshot), 'revision': 'revision'})

    monkeypatch.setattr(backend, '_run', run)
    assert asyncio.run(backend.download(recipe, None, lambda value: None)) == (str(snapshot), 'revision')
    assert link.is_symlink()
    assert stat.S_IMODE(target.stat().st_mode) == mode


def test_cached_weights_report_zero_transfer_without_rewriting_shared_main(tmp_path, monkeypatch):
    monkeypatch.setenv('HF_HOME', str(tmp_path / 'hf'))
    backend = local_inference.LocalInferenceBackend(tmp_path / 'workspace')
    monkeypatch.setenv('HF_HUB_CACHE', str(backend.cache))
    folder = backend.cache / 'models--org--model'
    snapshot = folder / 'snapshots/pinned'
    snapshot.mkdir(parents=True)
    (snapshot / 'config.json').write_text('{}')
    (folder / 'refs').mkdir()
    ref = folder / 'refs/main'
    ref.write_text('another-tool-revision')
    hub = ModuleType('huggingface_hub')
    hub.HfApi = lambda: SimpleNamespace(model_info=lambda *args, **kwargs:
        SimpleNamespace(sha='pinned', siblings=[SimpleNamespace(size=2, rfilename='config.json')]))
    hub.try_to_load_from_cache = lambda *args, **kwargs: str(snapshot / 'config.json')
    calls = []

    def snapshot_download(repo, **kwargs):
        calls.append((repo, kwargs['revision']))
        return str(snapshot)

    hub.snapshot_download = snapshot_download
    tqdm = ModuleType('tqdm.auto')
    tqdm.tqdm = type('Progress', (), {})
    monkeypatch.setitem(sys.modules, 'huggingface_hub', hub)
    monkeypatch.setitem(sys.modules, 'tqdm.auto', tqdm)
    messages = []
    monkeypatch.setattr(local_model_worker, 'emit', lambda **value: messages.append(value))
    local_model_worker.download('org/model', 'pinned')
    assert calls == [('org/model', 'pinned')]
    assert ref.read_text() == 'another-tool-revision'
    progress = [value for value in messages if 'completedBytes' in value]
    assert progress and all(value['completedBytes'] == value['totalBytes'] == 2 for value in progress)
    assert all(value['bytesPerSecond'] in (None, 0) for value in progress)
    assert messages[-1]['snapshot'] == str(snapshot)


def test_launch_pins_codec_snapshot_in_configured_hf_cache(tmp_path, monkeypatch):
    monkeypatch.setenv('HF_HOME', str(tmp_path / 'hf'))
    backend = local_inference.LocalInferenceBackend(tmp_path / 'workspace')
    backend.open()
    backend.python = Path(sys.executable)
    recipe = copy.deepcopy(load_catalog()['models'][2])
    cache = backend.cache
    snapshot = cache / ('models--' + recipe['modelId'].replace('/', '--')) / 'snapshots' / recipe['revision']
    snapshot.mkdir(parents=True)
    dependency = recipe['dependencies'][0]
    codec = cache / ('models--' + dependency['modelId'].replace('/', '--')) / 'snapshots' / dependency['revision']
    codec.mkdir(parents=True)
    captured = {}

    async def create(*args, **kwargs):
        captured.update(args=args, env=kwargs['env'])
        stdout = asyncio.StreamReader()
        stdout.feed_data(b'{"childPid":12345}\n')
        return SimpleNamespace(stdout=stdout, returncode=None)

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', create)

    async def run():
        try:
            process = await backend.launch(recipe, str(snapshot))
            process.log.close()
        finally:
            await backend.close()

    asyncio.run(run())
    args = captured['args']
    assert 'vllm_omni.entrypoints.cli.main' in args
    assert '--worker-cls' not in args
    assert args.count('--hf-overrides') == 1
    overrides = json.loads(args[args.index('--hf-overrides') + 1])
    assert overrides['audio_tokenizer_pretrained_name_or_path'] == str(codec)
    assert overrides['head_dim'] == 64
    assert captured['env']['HF_HOME'] == str(tmp_path / 'hf')
    assert captured['env']['HF_HUB_CACHE'] == str(cache)
    assert captured['env']['HF_HUB_OFFLINE'] == '1'
    assert recipe == load_catalog()['models'][2]


def test_missing_pinned_codec_fails_before_launching_another_cached_version(tmp_path, monkeypatch):
    backend = local_inference.LocalInferenceBackend(tmp_path / 'workspace')
    backend.open()
    recipe = load_catalog()['models'][2]
    snapshot = backend.cache / ('models--' + recipe['modelId'].replace('/', '--')) / 'snapshots' / recipe['revision']
    snapshot.mkdir(parents=True)
    dependency = recipe['dependencies'][0]
    (backend.cache / ('models--' + dependency['modelId'].replace('/', '--')) / 'snapshots/another-version').mkdir(parents=True)

    async def forbidden(*args, **kwargs):
        pytest.fail('An inference process started without its pinned codec')

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', forbidden)

    async def run():
        try:
            with pytest.raises(ProjectError) as error:
                await backend.launch(recipe, str(snapshot))
            assert error.value.code == 'local_model_download'
        finally:
            await backend.close()

    asyncio.run(run())


def test_old_private_snapshot_is_rejected_without_moving_or_deleting_it(tmp_path, monkeypatch):
    backend = local_inference.LocalInferenceBackend(tmp_path / 'workspace')
    backend.open()
    recipe = load_catalog()['models'][1]
    snapshot = backend.root / 'models/hub' / ('models--' + recipe['modelId'].replace('/', '--')) / 'snapshots' / recipe['revision']
    snapshot.mkdir(parents=True)
    weights = snapshot / 'weights.bin'
    weights.write_bytes(b'existing-weights')

    async def forbidden(*args, **kwargs):
        pytest.fail('An inference process used the previous private cache')

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', forbidden)

    async def run():
        try:
            with pytest.raises(ProjectError) as error:
                await backend.launch(recipe, str(snapshot))
            assert error.value.code == 'local_model_download'
        finally:
            await backend.close()

    asyncio.run(run())
    assert weights.read_bytes() == b'existing-weights'
    assert not backend.cache.exists()


@pytest.mark.anyio
@pytest.mark.parametrize('recipe_id,metal_backend', [('moss-transcribe-diarize', 'mps'), ('qwen3-asr-0.6b', 'mlx')])
async def test_asr_launch_uses_metal_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                             recipe_id: str, metal_backend: str) -> None:
    backend = local_inference.LocalInferenceBackend(tmp_path)
    backend.open()
    backend.python = Path(sys.executable)
    recipe = next(item for item in load_catalog()['models'] if item['id'] == recipe_id)
    snapshot = backend.cache / ('models--' + recipe['modelId'].replace('/', '--')) / 'snapshots' / recipe['revision']
    snapshot.mkdir(parents=True)
    captured = []

    async def launch(*args: str, env: dict[str, str], **kwargs: object) -> SimpleNamespace:
        assert env['VLLM_METAL_BACKEND'] == metal_backend
        assert env['HF_HUB_OFFLINE'] == '1'
        captured.extend(args)
        stdout = asyncio.StreamReader()
        stdout.feed_data(b'{"childPid":12345}\n')
        return SimpleNamespace(stdout=stdout)

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', launch)
    try:
        process = await backend.launch(recipe, snapshot)
        process.log.close()
    finally:
        await backend.close()
    command = captured[captured.index('serve') + 1:]
    assert command[1:3] == ['-I', '-B']
    if metal_backend == 'mlx':
        assert command[3:7] == ['-m', 'vllm.entrypoints.cli.main', 'serve', str(snapshot)]
        assert command[command.index('--served-model-name') + 1] == 'Qwen/Qwen3-ASR-0.6B'
        return
    assert Path(command[3]).is_file()
    assert command[4:6] == ['serve', str(snapshot)]
    assert command[command.index('--max-model-len') + 1] == '16384'
    assert command[command.index('--kv-cache-memory-bytes') + 1] == str(2 << 30)
    assert '--no-async-scheduling' in command and '--no-enable-prefix-caching' in command
    monkeypatch.setattr(sys, 'argv', command[3:])
    monkeypatch.setattr(sys, 'path', list(sys.path))
    entry = SimpleNamespace(main=lambda: None)
    monkeypatch.setitem(sys.modules, 'vllm_omni.entrypoints.cli.main', entry)
    runpy.run_path(command[3], run_name='__main__')
    assert sys.argv[-2:] == ['--worker-cls', 'opendirector_asr_worker.TranscriptionWorker']
    assert str(Path(command[3]).resolve().parent) in sys.path


def test_asr_waits_for_mps_before_sampling_and_readback(monkeypatch: pytest.MonkeyPatch) -> None:
    events = []
    device = SimpleNamespace(synchronize=lambda: events.append('sync'))
    event = object()

    class AsyncOutput:
        copy_event = event

    class Worker:
        def sample_tokens(self, grammar: object) -> object:
            events.append('sample')
            return grammar

    for module, values in {
        'torch': dict(mps=device),
        'vllm.v1.worker.gpu.async_utils': dict(AsyncOutput=AsyncOutput),
        'vllm_metal.pytorch_backend.worker': dict(MPSWorker=Worker),
    }.items():
        monkeypatch.setitem(sys.modules, module, SimpleNamespace(**values))
    path = local_inference.WORKER.parent / 'local_asr' / 'opendirector_asr_worker.py'
    worker = runpy.run_path(str(path))['TranscriptionWorker']()
    result = worker.sample_tokens(AsyncOutput())
    assert result.recorded_copy_event is event
    result.copy_event.synchronize()
    assert events == ['sync', 'sample', 'sync']
    assert worker.sample_tokens(None) is None


def test_moss_worker_checks_adapter_bytes_before_deserializing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / 'adapter.safetensors'
    expected = b'base'
    path.write_bytes(b'sft!')
    digest = hashlib.sha256(expected).hexdigest()
    load = Mock(side_effect=EOFError)

    class Pipeline:
        transformer = object()
        load_weights = Mock()

    moss = SimpleNamespace(MOSSImagePipeline=Pipeline, get_mossimage_post_process_func=None,
                           get_mossimage_pre_process_func=None)
    worker = local_inference.WORKER.parent / 'local_moss_image' / 'serve.py'
    monkeypatch.setattr(sys, 'argv', [str(worker), str(path), digest, 'serve', 'snapshot'])
    monkeypatch.setattr(sys, 'path', list(sys.path))
    with patch.dict(sys.modules, {
        'torch': SimpleNamespace(nn=SimpleNamespace(Module=object)),
        'torch.nn.functional': SimpleNamespace(linear=None),
        'safetensors.torch': SimpleNamespace(load=load),
        'vllm.logger': SimpleNamespace(init_logger=Mock()),
        'vllm_omni.diffusion.models.mossimage': SimpleNamespace(pipeline_mossimage=moss),
        'vllm_omni.diffusion.models.mossimage.pipeline_mossimage': moss,
        'vllm_omni.diffusion.registry': SimpleNamespace(register_diffusion_model=Mock()),
        'vllm_omni.entrypoints.cli.main': SimpleNamespace(main=Mock()),
    }):
        pipeline = runpy.run_path(str(worker), run_name='__main__')['DistilledPipeline']
        assert sys.argv[1:] == ['serve', 'snapshot']
        instance = pipeline.__new__(pipeline)
        with pytest.raises(ValueError, match='SHA-256'):
            instance.load_weights([])
        load.assert_not_called()
        path.write_bytes(expected)
        with pytest.raises(EOFError):
            instance.load_weights([])
        load.assert_called_once_with(expected)


@pytest.mark.parametrize('override', [False, True])
def test_managed_cuda_does_not_override_hf_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: bool,
) -> None:
    monkeypatch.setattr(local_inference.local_hardware, 'nvidia_gpus', lambda: ())
    home = tmp_path / 'hf'
    monkeypatch.setenv('HF_HOME', str(home))
    cache = tmp_path / 'shared' if override else home / 'hub'
    if override:
        monkeypatch.setenv('HF_HUB_CACHE', str(cache))
    monkeypatch.setenv('HF_ENDPOINT', 'https://mirror.example.test')
    monkeypatch.setenv('VLLM_API_KEY', 'not-for-downloads')
    backend = CudaInferenceBackend(tmp_path / 'workspace')
    assert backend.environment()['HF_ENDPOINT'] == 'https://mirror.example.test'
    assert 'VLLM_API_KEY' not in backend.environment()
    assert backend.cache == cache
    assert backend.runtime.is_relative_to(backend.root)
    assert backend.environment()['HF_HOME'] == str(home)
    assert backend.environment()['HF_HUB_CACHE'] == str(cache)
    assert backend.environment()['HF_MODULES_CACHE'] == str(backend.root / 'cache/hf-modules')
    for recipe in backend.catalog['models']:
        for item in (recipe, *recipe.get('dependencies', [])):
            assert backend.snapshot_directory(item).is_relative_to(cache)
    assert not backend.open()
    recipe = backend.catalog['models'][0]
    backend.save([dict(recipeId=recipe['id'], installed=True, revision=recipe['revision'],
                       snapshot=str(tmp_path / 'moss-image-sft-4step'))])
    asyncio.run(backend.close())
    assert backend.open()[0]['installed'] is False
    asyncio.run(backend.close())
    monkeypatch.setattr(backend, 'inspect_weights', lambda item: (item['downloadBytes'], True))
    assert backend.open()[0]['snapshot'] == str(cache / 'moss-image-sft-4step')
    asyncio.run(backend.close())


def test_all_engines_share_user_cache_and_h3_removes_only_its_files(tmp_path, monkeypatch):
    from opendirector.local_h3 import catalog
    from opendirector.local_h3.installer import Installer

    monkeypatch.setattr(local_inference.local_hardware, 'nvidia_gpus', lambda: ())
    for key, path, hub in [
        (None, None, tmp_path / 'home/.cache/huggingface/hub'),
        ('HF_HOME', tmp_path / 'hf', tmp_path / 'hf/hub'),
        ('HF_HUB_CACHE', tmp_path / 'custom', tmp_path / 'custom'),
    ]:
        if key:
            monkeypatch.setenv(key, str(path))
        assert local_inference.LocalInferenceBackend(tmp_path).cache == hub
        assert CudaInferenceBackend(tmp_path).cache == hub
        installer = Installer(tmp_path / 'runtime')
        assert installer.layout.models == hub
        weight = hub / catalog.FRAME_MODEL.path
        weight.parent.mkdir(parents=True)
        weight.touch()
        sibling = weight.with_name('other.safetensors')
        sibling.write_bytes(b'other')
        (hub / 'vae').mkdir()
        other = hub / 'models--owner--other/config.json'
        other.parent.mkdir(parents=True)
        other.write_text('{}')
        installer.uninstall(models=True)
        assert not weight.exists()
        assert sibling.read_bytes() == b'other'
        assert (hub / 'vae').is_dir()
        assert other.read_text() == '{}'
    existing = tmp_path / 'runtime/models'
    existing.mkdir()
    (existing / 'weights.part').touch()
    assert Installer(tmp_path / 'runtime').layout.models == existing


@pytest.mark.parametrize('model', ['moss-image-sft', 'moss-image-base'])
def test_cuda_managed_merge_retries_without_replacing_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str,
) -> None:
    monkeypatch.setattr(local_inference.local_hardware, 'nvidia_gpus', lambda: ())
    backend = CudaInferenceBackend(tmp_path)
    source = next(r for r in load_catalog()['models'] if r['id'] == model)
    source['downloadBytes'] = 2
    adapter = source['optionalAdapter']
    adapter['bytes'] = 3
    recipe = build_cuda_recipe(source)
    monkeypatch.setattr(cuda_inference, 'SOURCE_CATALOG', {'models': [source]})
    monkeypatch.setattr(backend, 'check_gpu_memory', lambda: None)
    monkeypatch.setattr(local_inference.local_hardware, 'disk_free_bytes', lambda _: 1024 ** 3)
    target = backend.snapshot_directory(recipe)
    raw = backend.snapshot_directory(source)
    lora = backend.snapshot_directory(adapter) / adapter['file']
    attempts = []

    async def worker(args: list[str | Path], *, log_id: str, on_progress: Progress, env=None) -> None:
        if args[4] == 'download':
            assert args[5:7] == [source['modelId'], source['revision']]
            raw.mkdir(parents=True)
            (raw / 'model_index.json').write_text('{}')
            on_progress(dict(artifact=source['modelId'], snapshot=str(raw.resolve()), revision=source['revision']))
        elif args[4] == 'download-adapter':
            assert json.loads(args[5]) == adapter
            lora.parent.mkdir(parents=True)
            lora.write_bytes(b'abc')
        else:
            assert Path(args[3]).is_file()
            assert args[4:8] == ['--model', model, raw, lora]
            out = args[-1]
            attempts.append(out)
            folder = out / 'transformer'
            folder.mkdir(parents=True)
            if len(attempts) == 1:
                raise asyncio.CancelledError
            (folder / 'test.safetensors').write_bytes(b'generated')
            (folder / 'diffusion_pytorch_model.safetensors.index.json').write_text(
                json.dumps({'weight_map': {'test': 'test.safetensors'}}))
            (out / 'model_index.json').write_text('{}')
            size = sum(p.stat().st_size for p in out.rglob('*') if p.is_file())
            (out / 'ready.json').write_text(json.dumps(dict(
                payloadBytes=size, source=source['revision'], lora=adapter['revision'],
                sha256=adapter['sha256'], modules=252)))

    monkeypatch.setattr(backend, '_run', worker)
    events = []
    with pytest.raises(ProjectError) as error:
        asyncio.run(backend.download(recipe, None, events.append))
    assert error.value.code == 'local_model_disk' and not raw.exists()
    monkeypatch.setattr(local_inference.local_hardware, 'disk_free_bytes', lambda _: 70 << 30)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(backend.download(recipe, None, events.append))
    assert not attempts[0].exists() and not target.exists()
    assert lora.read_bytes() == b'abc'
    first_revision = next(e['revision'] for e in events if 'revision' in e)
    assert first_revision == adapter['revision']
    assert asyncio.run(backend.download(recipe, first_revision, events.append)) == (str(target), first_revision)
    assert any(e.get('phase') == 'merging_adapter' and e['total'] == adapter['projectionCount'] for e in events)
    assert events[-1]['phase'] == 'finalizing_download'
    assert asyncio.run(backend.download(recipe, first_revision, events.append)) == (str(target), first_revision)
    assert len(attempts) == 2
    shard = target / 'transformer/test.safetensors'
    shard.write_bytes(b'other')
    with pytest.raises(ProjectError) as error:
        asyncio.run(backend.download(recipe, first_revision, events.append))
    assert error.value.code == 'local_cuda_weights'
    assert shard.read_bytes() == b'other'
    assert (raw / 'model_index.json').read_text() == '{}'


def test_cuda_download_resolves_missing_yue_decoder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_inference.local_hardware, 'nvidia_gpus', lambda: ())
    backend = CudaInferenceBackend(tmp_path)
    recipe = next(r for r in backend.catalog['models'] if r['operation'] == 'music')
    decoder, = recipe['dependencies']
    snapshot = backend.snapshot_directory(recipe)
    snapshot.mkdir(parents=True)
    for name in recipe['requiredFiles']:
        (snapshot / name).write_bytes(b'fixture')

    async def fetch(args: list[str | Path], *, log_id: str, on_progress: Progress, env=None) -> None:
        assert args[4:7] == ['download', 'm-a-p/YuE2-3B', recipe['revision']]
        assert json.loads(args[7]) == [decoder]
        cache = backend.snapshot_directory(decoder)
        cache.mkdir(parents=True)
        for name in decoder['requiredFiles']:
            (cache / name).write_bytes(b'fixture')
        on_progress(dict(artifact=recipe['modelId'], snapshot=str(snapshot.resolve()), revision=recipe['revision']))

    monkeypatch.setattr(backend, '_run', fetch)
    for _ in range(2):
        assert asyncio.run(backend.download(recipe, None, lambda _: None)) == (str(snapshot), recipe['revision'])


@pytest.mark.parametrize('code,attempts', [(502, 3), (403, 1), (404, 1)])
def test_hub_metadata_retries_only_transient_failures(
    monkeypatch: pytest.MonkeyPatch, code: int, attempts: int,
) -> None:
    request = httpx.Request('GET', 'https://mirror.example.test')
    error = httpx.HTTPStatusError('unavailable', request=request, response=httpx.Response(code))
    api = Mock()
    api.model_info.side_effect = error
    sleep = Mock()
    monkeypatch.setattr(local_model_worker.time, 'sleep', sleep)
    with pytest.raises(httpx.HTTPStatusError):
        local_model_worker.fetch_model_info(api.model_info, 'org/model', 'pinned')
    assert api.model_info.call_count == attempts
    assert sleep.call_count == attempts - 1
    api.model_info.assert_called_with('org/model', revision='pinned', files_metadata=True)


def test_hub_metadata_recovers_after_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Mock()
    api.model_info.side_effect = [httpx.ReadTimeout('timeout'), 'result']
    monkeypatch.setattr(local_model_worker.time, 'sleep', Mock())
    assert local_model_worker.fetch_model_info(api.model_info, 'org/model', 'pinned') == 'result'


@pytest.mark.parametrize('index', ['{}', '{"weight_map": null}', '{"weight_map": {"layer": "../weights"}}'])
def test_cuda_rejects_invalid_merge_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, index: str) -> None:
    monkeypatch.setattr(local_inference.local_hardware, 'nvidia_gpus', lambda: ())
    backend = CudaInferenceBackend(tmp_path)
    recipe = next(item for item in backend.catalog['models'] if item['id'] == 'moss-image-sft-cuda-4step')
    snapshot = backend.snapshot_directory(recipe)
    folder = snapshot / 'transformer'
    folder.mkdir(parents=True)
    (snapshot / 'model_index.json').write_text('{}')
    (snapshot / 'weights').write_bytes(b'weights')
    (folder / 'diffusion_pytorch_model.safetensors.index.json').write_text(index)
    payload = sum(file.stat().st_size for file in snapshot.rglob('*') if file.is_file())
    adapter = recipe['mergedAdapter']
    (snapshot / 'ready.json').write_text(json.dumps({
        'payloadBytes': payload, 'source': recipe['sourceRevision'], 'lora': recipe['revision'],
        'sha256': adapter['sha256'], 'modules': adapter['projectionCount'],
    }))
    with pytest.raises(ProjectError) as error:
        backend.verify_weights(recipe)
    assert error.value.code == 'local_cuda_weights'

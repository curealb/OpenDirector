import asyncio
import copy
import json
from pathlib import Path
import stat
import sys
from types import ModuleType, SimpleNamespace

import pytest

from opendirector.domain.providers.local_models import load_catalog
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import local_inference, local_model_worker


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
    assert backend.runtime == backend.root / 'runtime'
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

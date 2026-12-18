import asyncio
import hashlib
import importlib.metadata
import json
from pathlib import Path
import sys
import tomllib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from opendirector.domain.providers.local_models import load_catalog
from opendirector.domain.projects import ProjectError
from opendirector import local_download_sources as sources
from opendirector.infrastructure import download_sources as uv_sources, local_inference, local_model_worker
from opendirector.infrastructure.cuda_inference import CATALOG, CUDA_PROJECT


pytestmark = pytest.mark.cpu


def test_runtime_lock_matches_manifest_and_pins_upstream_omni_with_matching_metal_artifacts():
    spec = load_catalog()['runtime']
    project = local_inference.RUNTIME_PROJECT
    for filename, field in [('pyproject.toml', 'projectSha256'), ('uv.lock', 'lockSha256')]:
        assert hashlib.sha256((project / filename).read_bytes()).hexdigest() == spec[field]
    lock = tomllib.loads((project / 'uv.lock').read_text())
    packages = {item['name']: item for item in lock['package']}
    for name, version in spec['versions'].items():
        assert packages[name]['version'] == version
    assert packages['vllm-omni']['source']['url'] == (
        'https://github.com/vllm-project/vllm-omni/archive/'
        'bd7b9d822abb74bca2c407d983368967762521e7.zip')
    assert packages['torch']['version'] == '2.16.0.dev20261130'
    assert packages['mlx']['version'] == '0.32.5'
    for name in ['torch', 'torchvision', 'torchaudio']:
        assert packages[name]['source']['url'].startswith('https://download-r2.pytorch.org/whl/nightly/cpu/')
        assert packages[name]['wheels'][0]['hash'].startswith('sha256:')
    assert all('git' not in item['source'] for item in lock['package'])
    for item in lock['package']:
        if item['source'].get('virtual') is not None:
            continue
        assert any(artifact.get('hash', '').startswith('sha256:')
                   for artifact in ([item['sdist']] if item.get('sdist') else []) + item.get('wheels', [])), item['name']


def backend_at(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(tmp_path))
    backend = local_inference.LocalInferenceBackend(tmp_path)
    monkeypatch.setattr(backend, 'device', lambda: {'supported': True})
    monkeypatch.setattr(backend, 'disk_space', lambda: {
        'runtimeFreeBytes': 20 * local_inference.GIB, 'weightsFreeBytes': 20 * local_inference.GIB})
    return backend


def test_existing_manifest_does_not_skip_frozen_sync_and_repairs_drift(tmp_path, monkeypatch):
    backend = backend_at(tmp_path, monkeypatch)
    spec = load_catalog()['runtime']
    backend.runtime.mkdir()
    (backend.runtime / 'bin').mkdir()
    (backend.runtime / 'bin/python').touch()
    marker = backend.runtime / 'manifest.json'
    marker.write_text(json.dumps(spec))
    commands = []

    async def run(arguments, **options):
        commands.append((list(map(str, arguments)), options))

    monkeypatch.setattr(backend, '_run', run)
    asyncio.run(backend.prepare(spec))
    command, options = commands[0]
    assert command[1:6] == ['-I', '-B', '-m', 'uv', 'sync']
    assert '--frozen' in command and '--no-managed-python' in command
    assert options['env']['UV_PROJECT_ENVIRONMENT'] == str(backend.runtime)
    assert options['env']['UV_PYTHON_DOWNLOADS'] == 'never'
    assert options['env']['UV_CACHE_DIR'] == str(tmp_path / 'cache/uv')
    assert commands[-1][0][0] == str(backend.runtime / 'bin/python')
    assert json.loads(marker.read_text()) == spec


def test_corrupt_lock_is_rejected_before_any_installer_runs(tmp_path, monkeypatch):
    backend = backend_at(tmp_path / 'root', monkeypatch)
    project = tmp_path / 'tampered-project'
    project.mkdir()
    (project / 'pyproject.toml').write_bytes((local_inference.RUNTIME_PROJECT / 'pyproject.toml').read_bytes())
    (project / 'uv.lock').write_text('tampered')
    monkeypatch.setattr(local_inference, 'RUNTIME_PROJECT', project)

    async def forbidden(*_, **__):
        pytest.fail('Installer ran with a corrupt lock')

    monkeypatch.setattr(backend, '_run', forbidden)
    with pytest.raises(ProjectError) as failure:
        asyncio.run(backend.prepare(load_catalog()['runtime']))
    assert failure.value.code == 'local_model_runtime'


def test_failed_sync_never_writes_a_ready_manifest(tmp_path, monkeypatch):
    backend = backend_at(tmp_path, monkeypatch)

    async def failed(*_, **__):
        backend.runtime.mkdir()
        raise RuntimeError('Package artifact unavailable')

    monkeypatch.setattr(backend, '_run', failed)
    with pytest.raises(RuntimeError, match='artifact unavailable'):
        asyncio.run(backend.prepare(load_catalog()['runtime']))
    assert not (backend.runtime / 'manifest.json').exists()


@pytest.mark.parametrize('package,built', [
    ('torch', '2.14.0'), ('torch', '2.16.0.dev20261130'),
    ('mlx', '0.32.4'), ('mlx', '0.32.5'),
])
def test_native_metal_abi_is_checked_before_readiness(tmp_path, monkeypatch, package, built):

    expected = {'torch': '2.16.0.dev20261130', 'mlx': '0.32.5'}
    paths = {'vllm_metal/pytorch_backend/_mps_ops.torch-version': 'torch',
             'vllm_metal/metal/_paged_ops.mlx-version': 'mlx'}
    for name, required in expected.items():
        (tmp_path / name).write_text((built if name == package else required) + '\n')
    monkeypatch.setattr(importlib.metadata, 'version', expected.__getitem__)
    class Metadata:
        def locate_file(self, name):
            return tmp_path / paths[name]
    monkeypatch.setattr(importlib.metadata, 'distribution', lambda _: Metadata())
    if built == expected[package]:
        local_model_worker.verify_runtime(expected)
    else:
        with pytest.raises(RuntimeError, match='native (MPS|MLX) extension'):
            local_model_worker.verify_runtime(expected)


def test_cuda_lock_matches_packaged_manifest() -> None:
    spec = CATALOG['runtime']
    for filename, field in [('pyproject.toml', 'projectSha256'), ('uv.lock', 'lockSha256')]:
        assert hashlib.sha256((CUDA_PROJECT / filename).read_bytes()).hexdigest() == spec[field]
    lock = tomllib.loads((CUDA_PROJECT / 'uv.lock').read_text())
    versions = {item['name']: item['version'] for item in lock['package']}
    assert 'vllm-metal' not in versions
    assert {'vllm', 'vllm-omni', 'torch', 'huggingface-hub'} <= spec['versions'].keys()
    for package, required in spec['versions'].items():
        assert versions[package] == required


def test_cuda_verification_rejects_unusable_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importlib.metadata, 'version', lambda name: '1')
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False)))
    with pytest.raises(RuntimeError, match='CUDA'):
        local_model_worker.verify_runtime({'vllm': '1', 'torch': '1'})


@pytest.mark.parametrize(('recipe_id', 'override', 'seconds'), [
    ('breeze-tts-2-cuda', None, 1800),
    ('breeze-tts-2-cuda', 5, 5),
    ('breeze-tts-2', None, 600),
    ('moss-image-sft-cuda-4step', None, 600),
])
def test_cold_breeze_cuda_warmup_budget(
    monkeypatch: pytest.MonkeyPatch, recipe_id: str, override: int | None, seconds: int,
) -> None:
    recipe = next(x for x in CATALOG['models'] + load_catalog()['models'] if x['id'] == recipe_id)
    deadline = Mock(wraps=asyncio.timeout)
    monkeypatch.setattr(asyncio, 'timeout', deadline)
    options = {} if override is None else {'timeout': override}
    with pytest.raises(ProjectError):
        asyncio.run(local_inference.LocalInferenceBackend.ready(None, SimpleNamespace(alive=False), recipe, **options))
    deadline.assert_called_once_with(seconds)


def test_cache_miss_routes_frozen_downloads_and_recovers_one_source(tmp_path, monkeypatch):

    backend = backend_at(tmp_path, monkeypatch)
    (tmp_path / 'logs').mkdir()
    backend.runtime.mkdir()
    log = tmp_path / 'logs/runtime.log'
    config = tmp_path / 'download-sources.toml'
    config.write_text('[policy]\nmode="custom"\n[sources.pypi]\nmirrors=["https://mirror.test/packages/"]')
    project = local_inference.RUNTIME_PROJECT
    original = (project / 'uv.lock').read_text()
    attempts = []

    async def probe(client, url, timeout):
        assert url.startswith('https://mirror.test/packages/') and url.endswith('.whl')
        return 0.1

    async def run(args, **options):
        if 'sync' not in args:
            return
        directory = args[args.index('--project') + 1]
        assert '--frozen' in args
        attempts.append(directory)
        if '--offline' in args:
            with log.open('a') as output:
                output.write('Network connectivity is disabled')
            raise RuntimeError
        if directory != project:
            routed = (directory / 'uv.lock').read_text()
            assert routed != original
            assert routed.replace('https://mirror.test/packages/', sources.ORIGINS['pypi']) == original
            with log.open('a') as output:
                output.write('Failed to fetch https://mirror.test/packages/missing.whl')
            raise RuntimeError

    monkeypatch.setattr(sources, 'probe', probe)
    monkeypatch.setattr(backend, '_run', run)
    asyncio.run(backend.prepare(load_catalog()['runtime']))
    assert len(attempts) == 3 and attempts[0] == attempts[2] == project
    assert not attempts[1].exists()
    assert (project / 'uv.lock').read_text() == original
    assert 'https://mirror.test/packages/' in sources.read_health(tmp_path / 'source-health.json')[0]
    attempts.clear()
    asyncio.run(backend.prepare(load_catalog()['runtime']))
    assert attempts == [project, project]


@pytest.mark.parametrize('config', [
    '[policy]\nmode="official-only"', 'invalid', '[policy]\nmode="unknown"',
    '[sources.pypi]\nmirrors=["http://mirror.test/"]',
    '[sources.pypi]\nmirrors=["https://secret@mirror.test/"]',
    '[sources.pypi]\nmirrors=["https://mirror.test/../"]',
])
def test_official_or_invalid_config_never_probes(tmp_path, monkeypatch, config):

    (tmp_path / 'download-sources.toml').write_text(config)
    (tmp_path / 'logs').mkdir()
    calls = []

    async def run(directory, offline):
        calls.append(offline)
        assert directory == CUDA_PROJECT
        if offline:
            with (tmp_path / 'logs/runtime.log').open('a') as log:
                log.write('uv is set to offline mode')
            raise RuntimeError

    monkeypatch.setattr(sources, 'probe', lambda *_: pytest.fail('unexpected probe'))
    asyncio.run(uv_sources.sync_runtime(tmp_path, CUDA_PROJECT, run))
    assert calls == [True, False]
    assert 'secret' not in (tmp_path / 'logs/runtime.log').read_text()


def test_auto_ranks_verified_wheel_responses_and_keeps_origin_fallback(tmp_path, monkeypatch):

    policy = sources.policy_for(tmp_path)
    origin = sources.ORIGINS['pypi']
    a, b, c = policy.mirrors['pypi']

    async def probe(client, url, timeout):
        assert timeout == 3
        return {a: None, b: .2, c: .1, origin: .15}[url.removesuffix('test.whl')]

    monkeypatch.setattr(sources, 'probe', probe)
    assert asyncio.run(sources.ranked_sources('pypi', origin + 'test.whl', policy, {})) == [c, origin, b, a]


def test_probe_rejects_redirect_and_html():
    import httpx

    def respond(request):
        assert request.headers['Range'] == 'bytes=0-3'
        assert 'Authorization' not in request.headers
        return {'/redirect': httpx.Response(302, headers={'Location': 'https://other.test/file'}),
                '/html': httpx.Response(200, content=b'<html>'),
                '/wheel': httpx.Response(206, content=b'PK\x03\x04')}[request.url.path]

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            for path in ('redirect', 'html', 'wheel'):
                delay = await sources.probe(client, 'https://mirror.test/' + path, 1)
                assert (delay is not None) == (path == 'wheel')

    asyncio.run(check())


def test_torch_route_reused_offline_only_when_configured(tmp_path, monkeypatch):

    project = local_inference.RUNTIME_PROJECT
    mirror = sources.policy_for(tmp_path).mirrors['torch-mac'][0]
    path = tmp_path / 'source-health.json'
    seen = []

    async def run(directory, offline):
        assert offline
        seen.append(mirror in (directory / 'uv.lock').read_text())

    for last in [mirror, 'https://not-configured.test/']:
        sources.record_health(path, {}, {"torch-mac": last})
        asyncio.run(uv_sources.sync_runtime(tmp_path, project, run))
    assert seen == [True, False]


def test_github_archives_and_wheels_preserve_locked_hashes():

    content = (local_inference.RUNTIME_PROJECT / 'uv.lock').read_text()
    files = uv_sources.locked_files(content)
    assert len(files['github']) == 4
    assert sum(url.endswith('.zip') for url in files['github']) == 2
    prefix = 'https://proxy.example/github/'
    routed = uv_sources.routed_lock(content, files, {'github': prefix})
    assert all(url not in routed for url in files['github'])
    assert 'https://github.com/triton-lang/' in routed
    assert routed.replace(prefix, 'https://github.com/') == content


@pytest.mark.parametrize('adapter', [True, False])
def test_explicit_hub_first_then_toml_then_official(tmp_path, monkeypatch, adapter):
    monkeypatch.delenv('HF_HUB_OFFLINE', raising=False)
    backend = backend_at(tmp_path, monkeypatch)
    backend.python = Path(sys.executable)
    monkeypatch.setenv('HF_ENDPOINT', 'https://preferred.test/')
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'cache'))
    monkeypatch.setenv('HF_TOKEN', 'fixture')
    monkeypatch.setenv('HF_HUB_DISABLE_IMPLICIT_TOKEN', '0')
    monkeypatch.setattr(backend, 'cache', tmp_path / 'cache')
    (tmp_path / 'download-sources.toml').write_text(
        '[policy]\nmode="custom"\n[sources.huggingface]\nmirrors=["https://preferred.test","https://backup.test/"]')
    calls = []
    recipe = load_catalog()['models'][0]

    async def probe(client, name, endpoint, sample, timeout):
        assert calls == ['https://preferred.test']
        assert name == 'huggingface' and endpoint == 'https://backup.test'
        assert isinstance(sample, str if adapter else tuple)
        return .1

    async def worker(args, *, env, on_progress, log_id):
        endpoint = env['HF_ENDPOINT']
        calls.append(endpoint)
        if endpoint != 'https://huggingface.co':
            assert env['HF_HUB_DISABLE_IMPLICIT_TOKEN'] == '1' and 'HF_TOKEN' not in env
            on_progress({'sourceFailure': 503})
            raise RuntimeError
        assert env['HF_TOKEN'] == 'fixture'
        if not adapter:
            on_progress(dict(artifact=recipe['modelId'], snapshot='snapshot', revision=recipe['revision']))

    monkeypatch.setattr(sources, 'endpoint_probe', probe)
    monkeypatch.setattr(backend, '_run', worker)
    events = []
    if adapter:
        asyncio.run(backend.download_adapter(recipe, events.append))
    else:
        assert asyncio.run(backend.download(recipe, None, events.append)) == ('snapshot', recipe['revision'])
    assert not any('sourceFailure' in event for event in events)
    assert calls == ['https://preferred.test', 'https://backup.test', 'https://huggingface.co']
    assert list(sources.read_health(tmp_path / 'source-health.json')[0]) == ['https://backup.test']


def test_hub_local_failure_does_not_trigger_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'cache'))
    backend = backend_at(tmp_path, monkeypatch)
    backend.python = Path(sys.executable)
    monkeypatch.setenv('HF_ENDPOINT', 'https://preferred.test')
    calls = []

    async def worker(args, *, env, on_progress, log_id):
        calls.append(env['HF_ENDPOINT'])
        on_progress({'errorCode': 'local_model_disk'})
        raise RuntimeError

    monkeypatch.setattr(backend, '_run', worker)
    with pytest.raises(RuntimeError):
        asyncio.run(backend.download_adapter(load_catalog()['models'][0], lambda _: None))
    assert calls == ['https://preferred.test']


def test_hub_probe_checks_revision_and_payload():
    import httpx

    paths = []

    def respond(request):
        paths.append(request.url.path)
        assert 'authorization' not in request.headers
        if request.url.path.startswith('/api/'):
            return httpx.Response(200, json={'sha': 'pin', 'siblings': [{'rfilename': 'model.safetensors'}]})
        assert request.headers['range'] == 'bytes=0-3'
        return httpx.Response(206, content=b'data')

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            for rev in ('wrong', 'pin'):
                tested = await sources.endpoint_probe(client, 'huggingface', 'https://hub.example', ('org/id', rev), 1)
                assert (tested is not None) == (rev == 'pin')

    asyncio.run(check())
    assert paths == ['/api/models/org/id/revision/wrong', '/api/models/org/id/revision/pin',
                     '/org/id/resolve/pin/model.safetensors']


def test_worker_refuses_mismatched_model_commit(monkeypatch):
    messages = []
    monkeypatch.setattr(local_model_worker, 'emit', lambda **value: messages.append(value))
    hub = SimpleNamespace(HfApi=lambda: SimpleNamespace(model_info=lambda *args, **kwargs: SimpleNamespace(sha='b' * 40)),
                          snapshot_download=None, try_to_load_from_cache=None)
    monkeypatch.setitem(sys.modules, 'huggingface_hub', hub)
    monkeypatch.setitem(sys.modules, 'tqdm.auto', SimpleNamespace(tqdm=object))
    with pytest.raises(ValueError, match='revision'):
        local_model_worker.hub_command(['download', 'org/model', 'a' * 40, '[]'])
    assert messages[-1] == {'sourceFailure': 0}


@pytest.mark.parametrize('family', ['modelscope', 'huggingface'])
def test_windows_shared_routes_fallback_and_reuse(tmp_path, monkeypatch, family):
    from opendirector.local_h3 import catalog, modelscope
    from opendirector.local_h3.errors import LocalH3Error
    from opendirector.local_h3.installer import Installer
    from opendirector.local_h3.moss_runtime import MossInstaller

    monkeypatch.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(tmp_path))
    monkeypatch.setenv('HF_ENDPOINT', 'https://explicit.test')
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'weights'))
    (tmp_path / 'download-sources.toml').write_text(
        '[policy]\nmode="custom"\n[sources.modelscope]\nmirrors=["https://backup.test"]')
    installer = (MossInstaller if family == 'huggingface' else Installer)(tmp_path / 'windows')
    item = catalog.Artifact('model.bin', 3, hashlib.sha256(b'abc').hexdigest())
    monkeypatch.setattr(installer, 'model_files', lambda *args: [item])
    requests = []

    async def probe(*args):
        return .1

    def transfer(client, url, destination, **kwargs):
        requests.append(url)
        if len(requests) == 1:
            raise LocalH3Error('local_h3_download', path=item.path)
        destination.write_bytes(b'abc')
        return 'downloaded'

    monkeypatch.setattr(sources, 'endpoint_probe', probe)
    monkeypatch.setattr(modelscope, 'download', transfer)
    assert installer.ensure_models()[item.path] == 'downloaded'
    assert installer.ensure_models()[item.path] == 'reused'
    first = 'https://explicit.test' if family == 'huggingface' else 'https://backup.test'
    assert requests == [installer.artifact_url(item).replace(sources.ORIGINS[family], first), installer.artifact_url(item)]


def test_comfyui_and_pip_route_through_same_config(tmp_path, monkeypatch):
    from opendirector.local_h3 import catalog
    from opendirector.local_h3.errors import LocalH3Error
    from opendirector.local_h3.installer import Installer

    monkeypatch.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(tmp_path))
    (tmp_path / 'download-sources.toml').write_text(
        '[policy]\nmode="custom"\n[sources.comfyui]\nmirrors=["https://git.test/project.git"]'
        '\n[sources.pip]\nmirrors=["https://packages.test/simple"]')
    installer = Installer(tmp_path / 'windows')
    commands = []

    async def probe(*args):
        return .1

    def run(args):
        commands.append(args)
        if 'https://git.test/project.git' in args:
            raise LocalH3Error('local_h3_python', detail='fixture')

    monkeypatch.setattr(sources, 'endpoint_probe', probe)
    monkeypatch.setattr(installer, '_run', run)
    installer.ensure_source()
    installer._pip('pip', 'pip')
    assert [args[-2] for args in commands if 'clone' in args] == ['https://git.test/project.git', sources.ORIGINS['comfyui']]
    assert commands[-2][-1] == catalog.COMFYUI_COMMIT
    assert commands[-1][-2] == 'https://packages.test/simple'


def test_managed_python_fallback_uses_uv_release_path(tmp_path, monkeypatch):

    (tmp_path / 'logs').mkdir()
    log = tmp_path / 'logs/runtime.log'
    (tmp_path / 'download-sources.toml').write_text(
        '[policy]\nmode="custom"\n[sources.python]\nmirrors=["https://cpython.example/download"]')
    attempts = []

    async def sample():
        return '/release/python.tar.gz'

    async def probe(client, name, endpoint, path, timeout):
        assert name == 'python' and path == '/release/python.tar.gz'
        return .1

    async def install(project, offline, python_source=None):
        assert project == CUDA_PROJECT
        attempts.append(python_source)
        if offline:
            log.write_text('A managed Python download is available but uv is set to offline mode')
            raise RuntimeError
        if python_source != sources.ORIGINS['python']:
            with log.open('a') as output:
                output.write(python_source + '/release/python.tar.gz')
            raise RuntimeError

    monkeypatch.setattr(sources, 'endpoint_probe', probe)
    asyncio.run(uv_sources.sync_runtime(tmp_path, CUDA_PROJECT, install, managed=sample))
    assert attempts == [None, 'https://cpython.example/download', sources.ORIGINS['python']]


def test_explicit_hub_succeeds_before_any_probe(tmp_path, monkeypatch):

    monkeypatch.setenv('HF_ENDPOINT', 'https://preferred.example')
    (tmp_path / 'download-sources.toml').write_text('[sources.huggingface]\nmirrors=["https://mirror.example"]')
    monkeypatch.setattr(sources, 'ranked_sources', lambda *_: pytest.fail('unexpected probe'))
    route = sources.SourceRoute(tmp_path, 'huggingface', ('org/repo', 'revision'))
    assert asyncio.run(route.next()) == 'https://preferred.example'


def test_platform_miss_beats_first_locked_wheel_and_failed_probes_are_bounded(tmp_path, monkeypatch):
    origin = sources.ORIGINS['pypi']
    urls = [origin + name for name in ('win_amd64.whl', 'common-py3-none-any.whl', 'macosx_arm64.whl')]
    assert uv_sources.probe_sample('pypi', urls, b'', {}) == urls[1]
    miss = b'https://previous.example/packages/macosx_arm64.whl'
    assert uv_sources.probe_sample('pypi', urls, miss, {'pypi': 'https://previous.example/packages/'}) == urls[2]
    attempts = []

    async def probe(client, url, timeout):
        attempts.append(url)
        return None

    monkeypatch.setattr(sources, 'probe', probe)
    policy = sources.policy_for(tmp_path)
    route = sources.SourceRoute(tmp_path, 'pypi', urls[2], policy)
    assert asyncio.run(route.next()) == origin
    assert asyncio.run(route.next()) == policy.mirrors['pypi'][0]
    assert asyncio.run(route.next()) == policy.mirrors['pypi'][1]
    assert asyncio.run(route.next()) is None
    assert len(attempts) == 4 and all(url.endswith('macosx_arm64.whl') for url in attempts)


def test_shared_worker_missing_httpx_requires_targeted_repair(tmp_path, monkeypatch):
    backend = backend_at(tmp_path, monkeypatch)
    backend.python.parent.mkdir(parents=True)
    backend.python.touch(mode=0o700)
    (backend.runtime / 'manifest.json').write_text(json.dumps(backend.spec))
    for name in backend.spec['versions']:
        path = backend.site_packages / name.replace('-', '_') / '__init__.py'
        path.parent.mkdir(parents=True)
        path.touch()
    metal = backend.site_packages / 'vllm_metal/pytorch_backend'
    (metal / 'models').mkdir(parents=True)
    (metal / 'models/yue2.py').write_bytes(local_inference.WORKER.with_name('metal_yue2.py').read_bytes())
    (metal / 'omni.py').touch()
    (backend.site_packages / 'mlx/core.cpython-312-darwin.so').touch()
    assert backend.runtime_intact()
    package = backend.site_packages / 'httpx/__init__.py'
    package.unlink()
    assert not backend.runtime_intact()
    calls = []

    async def run(args, **options):
        calls.append(args)
        if 'sync' in args:
            assert args[-3:] == ['--reinstall-package', 'httpx', '--offline']
            package.touch()

    monkeypatch.setattr(backend, '_run', run)
    asyncio.run(backend.prepare(backend.spec))
    assert 'verify' in calls[-1] and backend.runtime_intact()

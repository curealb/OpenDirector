"""Isolated deployment UI fixture. Never installs a runtime or downloads weights."""
import argparse
import json
import os
from pathlib import Path
import shutil
import tempfile
import sys
from types import SimpleNamespace

import uvicorn
from fastapi import File, Form
from opendirector import local_hardware
from opendirector.domain.providers.local_models import load_catalog
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.local_h3 import catalog as h3_catalog, hardware as h3_hardware
from opendirector.local_h3 import modelscope as h3_modelscope
from opendirector.local_model_paths import huggingface_paths
from opendirector_api.main import create_app
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'python' / 'providers'))
from test_local_models import FakeBackend, FixtureEngine


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--port', type=int, default=8042)
args = parser.parse_args()
root = Path(tempfile.mkdtemp(prefix='opendirector-local-models-'))
os.environ['LOCALAPPDATA'] = str(root)
os.environ['OPENDIRECTOR_DESKTOP_DATA'] = str(root)
os.environ['OPENDIRECTOR_ROOT'] = str(root)
os.environ.pop('OPENDIRECTOR_LOCAL_MODELS_ROOT', None)
os.environ['HF_HOME'] = str(root / 'weights')
os.environ.pop('HF_HUB_CACHE', None)
for folder in ('.', 'weights'):
    (root / folder / 'New disk').mkdir(parents=True)
os.environ['OPENDIRECTOR_LOCAL_H3_ROOT'] = str(root / 'h3')


class MeterBackend(FakeBackend):
    async def launch(self, recipe, snapshot):
        with (self.root / 'logs' / (recipe['id'] + '.log')).open('a') as f:
            print('INFO fixture startup', file=f)
            print('Authorization: Bearer fixture-private-value', file=f)
        return await super().launch(recipe, snapshot)

    def memory_usage(self, device):
        if device['platform'] == 'Darwin':
            return {'gpuName': None, 'totalBytes': 16 << 30, 'usedBytes': 6 << 30}
        if device['platform'] == 'Windows':
            gpu, = local_hardware.nvidia_gpus()
            return {'gpuName': gpu.name, 'totalBytes': gpu.vram_mb << 20, 'usedBytes': gpu.vram_mb << 19}
        return None


backend = MeterBackend(root)
backend.cache = root / 'weights' / 'hub'
backend.gateway_url = f'http://127.0.0.1:{args.port}/fixture'
adapters = {}
for model in load_catalog()['models']:
    if model['id'] == 'moss-tts-nano':
        for item in (model, *model['dependencies']):
            snapshot = backend.snapshot_directory(item)
            snapshot.mkdir(parents=True)
            with (snapshot / 'weights').open('wb') as file:
                file.truncate(item['downloadBytes'] - sum(dep['downloadBytes'] for dep in item.get('dependencies', [])))
    if model['id'] == 'moss-image-sft':
        snapshot = backend.cache / ('models--' + model['modelId'].replace('/', '--')) / 'snapshots' / model['revision']
        snapshot.mkdir(parents=True)
        (snapshot / 'weights').write_bytes(b'fixture')
    if model.get('optionalAdapter'):
        adapter = model['optionalAdapter']
        path = backend.root / 'adapters' / model['id'] / adapter['file']
        adapters[model['id']] = (path, adapter['bytes'])
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('wb') as file:
            file.truncate(adapter['bytes'])
app = create_app(LocalProjects(root), local_inference_backend=backend)
original_engines = app.state.local_engines.engines
original_existing_parent = local_hardware.existing_parent
original_modelscope_verify = h3_modelscope.verify
sparse_runtime_files: set[str] = set()


def fixture_verify(path: Path, size: int, sha256: str) -> bool:
    try:
        resolved = str(Path(path).resolve())
        if (resolved in sparse_runtime_files and Path(path).is_file()
                and Path(path).stat().st_size == size):
            return True
    except OSError:
        pass
    return original_modelscope_verify(path, size, sha256)


h3_modelscope.verify = fixture_verify


@app.post('/fixture/{deployment_id}/v1/audio/transcriptions')
def transcribe(deployment_id: str, model: str = Form(), response_format: str = Form(), file: bytes = File()):
    deployment = app.state.local_models.record(deployment_id)
    assert deployment['state'] == 'ready' and deployment['recipeId'] == 'qwen3-asr-0.6b'
    assert model == 'Qwen/Qwen3-ASR-0.6B' and response_format == 'json' and file.startswith(b'RIFF')
    return {'text': 'Welcome to OpenDirector.'}


@app.post('/api/local-model-test/adapter/{installed}')
async def adapter_file(installed: bool):
    path, size = adapters['moss-image-sft']
    if installed:
        with path.open('wb') as file:
            file.truncate(size)
    else:
        path.unlink(missing_ok=True)
    return {'installed': installed}


@app.post('/api/local-model-test/extra')
async def extra() -> dict[str, bool]:
    registry = app.state.local_engines
    _, recipe = registry.resolve('moss-image-base')
    registry.engines = (*original_engines, FixtureEngine(recipe))
    return {'ok': True}


@app.post('/api/local-model-test/windows')
async def windows(low: bool = False, distinct: bool = False) -> dict[str, str]:
    app.state.local_engines.engines = original_engines
    app.state.local_models.device.update(platform='Windows', arch='AMD64', supported=False)
    local_hardware.host = lambda: local_hardware.Host(system='Windows', arch='AMD64', memory_bytes=64 << 30)
    card = local_hardware.NvidiaGpu(uuid='GPU-A', name='NVIDIA RTX 4090', vram_mb=24576, driver='590.2')
    free_bytes = round(19.1 * (1 << 30)) if low else 80 << 30
    local_hardware.disk_free_bytes = lambda _: free_bytes
    local_hardware.existing_parent = original_existing_parent
    models_root = (root / 'weights').resolve()

    def is_models(path: Path) -> bool:
        resolved = Path(path).resolve()
        return resolved == models_root or models_root in resolved.parents

    if distinct:
        local_hardware.existing_parent = lambda path: SimpleNamespace(
            stat=lambda: SimpleNamespace(st_dev=2 if is_models(path) else 1))
        h3_hardware.volume_label = lambda path: 'D:\\' if is_models(path) else 'C:\\'
    else:
        h3_hardware.volume_label = lambda path: 'C:\\'
    if low:
        card = local_hardware.NvidiaGpu(uuid='GPU-B', name='NVIDIA RTX 3060 Laptop GPU', vram_mb=6144, driver='590.2')
    local_hardware.nvidia_gpus = lambda: (card,)
    moss_engine = next((engine for engine in app.state.local_engines.engines
                        if getattr(engine, 'directory_key', None) == 'moss-image-sft-comfyui'), None)
    if moss_engine is not None:
        installer = moss_engine.manager.installer
        installer.fixture_windows_distinct = distinct
        current = installer.space_plan
        if not getattr(current, '__fixture_windows_volume__', False):
            def space_plan_windows(files, *args, **kwargs):
                result = current(files, *args, **kwargs)
                if isinstance(result, list):
                    distinct_now = getattr(installer, 'fixture_windows_distinct', False)
                    labels = (['C:\\', 'D:\\']
                              if distinct_now and len(result) > 1
                              else ['C:\\'] * len(result))
                    return [{**row, 'volume': labels[index] if index < len(labels) else labels[-1]}
                            for index, row in enumerate(result)]
                return result
            space_plan_windows.__fixture_windows_volume__ = True
            installer.space_plan = space_plan_windows
    return {'platform': 'Windows'}


@app.post('/api/local-model-test/space')
async def free_space():
    local_hardware.disk_free_bytes = lambda _: 80 << 30
    return {'ok': True}


@app.post('/api/local-model-test/moss-runtime')
async def moss_runtime(state: str = 'missing') -> dict[str, object]:
    engine = next(engine for engine in app.state.local_engines.engines
                  if getattr(engine, 'directory_key', None) == 'moss-image-sft-comfyui')
    runtime_dir = engine.manager.installer.layout.root / 'runtime'
    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)
    sparse_runtime_files.clear()
    artifacts = getattr(h3_catalog, 'RUNTIME_ARTIFACTS', ())
    if state in ('full', 'partial') and artifacts:
        runtime_dir.mkdir(parents=True)
        if state == 'full':
            for item in artifacts:
                target = runtime_dir / item.filename
                with target.open('wb') as handle:
                    handle.truncate(item.size)
                sparse_runtime_files.add(str(target.resolve()))
        else:
            portable = artifacts[0]
            chunk = h3_modelscope.CHUNK_BYTES
            cached_chunks = min(32, (portable.size + chunk - 1) // chunk)
            part = runtime_dir / (portable.filename + '.part')
            with part.open('wb') as handle:
                handle.truncate(portable.size)
            done = [[index, start, min(start + chunk, portable.size) - 1]
                    for index, start in enumerate(range(0, cached_chunks * chunk, chunk))]
            part.with_name(part.name + '.json').write_text(json.dumps({
                'size': portable.size, 'sha256': portable.sha256,
                'done': done}), encoding='utf-8')
    elif state in ('full', 'partial'):
        state = 'legacy-missing'
    return {'state': state}


@app.post('/api/local-model-test/verified-weights')
async def verified_weights() -> dict[str, int]:
    _, models = huggingface_paths()
    count = 0
    for artifact in h3_catalog.artifacts_for(h3_catalog.CAPABILITY_IDS):
        path = models / artifact.path
        if path.is_file() and path.stat().st_size == artifact.size:
            h3_hardware.remember_verified_weight(path, artifact)
            count += 1
    return {'verified': count}


@app.post('/api/local-model-test/linux')
async def linux() -> dict[str, str]:
    app.state.local_engines.engines = original_engines
    app.state.local_models.device.update(platform='Linux', arch='x86_64', supported=False)
    return {'platform': 'Linux'}


@app.post('/api/local-model-test/mac')
async def mac() -> dict[str, str]:
    app.state.local_models.device.update(backend.device())
    return {'platform': 'Darwin'}


@app.post('/api/local-model-test/hold')
async def hold():
    backend.hold_download.clear()
    return {'held': True}


@app.post('/api/local-model-test/release')
async def release():
    backend.hold_download.set()
    return {'held': False}


@app.post('/api/local-model-test/hold-startup')
async def hold_startup():
    backend.hold_ready.clear()
    return {'held': True}


@app.post('/api/local-model-test/release-startup')
async def release_startup():
    backend.hold_ready.set()
    return {'held': False}


uvicorn.run(app, host='127.0.0.1', port=args.port)

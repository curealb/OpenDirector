"""Isolated deployment UI fixture. Never installs a runtime or downloads weights."""
import argparse
import os
from pathlib import Path
import tempfile
import sys

import uvicorn
from fastapi import File, Form
from opendirector import local_hardware
from opendirector.domain.providers.local_models import load_catalog
from opendirector.infrastructure.local_projects import LocalProjects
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
async def windows(low: bool = False) -> dict[str, str]:
    app.state.local_engines.engines = original_engines
    app.state.local_models.device.update(platform='Windows', arch='AMD64', supported=False)
    local_hardware.host = lambda: local_hardware.Host(system='Windows', arch='AMD64', memory_bytes=64 << 30)
    card = local_hardware.NvidiaGpu(uuid='GPU-A', name='NVIDIA RTX 4090', vram_mb=24576, driver='590.2')
    local_hardware.disk_free_bytes = lambda _: round(19.1 * (1 << 30)) if low else 80 << 30
    if low:
        card = local_hardware.NvidiaGpu(uuid='GPU-B', name='NVIDIA RTX 3060 Laptop GPU', vram_mb=6144, driver='590.2')
    local_hardware.nvidia_gpus = lambda: (card,)
    return {'platform': 'Windows'}


@app.post('/api/local-model-test/space')
async def free_space():
    local_hardware.disk_free_bytes = lambda _: 80 << 30
    return {'ok': True}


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

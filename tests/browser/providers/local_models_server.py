"""Isolated deployment UI fixture. Never installs a runtime or downloads weights."""
import argparse
import os
from pathlib import Path
import tempfile
import sys

import uvicorn
from opendirector import local_hardware
from opendirector.domain.providers.local_models import load_catalog
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api.main import create_app
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'python' / 'providers'))
from test_local_models import FakeBackend


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--port', type=int, default=8042)
args = parser.parse_args()
root = Path(tempfile.mkdtemp(prefix='opendirector-local-models-'))
os.environ['OPENDIRECTOR_LOCAL_H3_ROOT'] = str(root / 'h3')
backend = FakeBackend(root)
backend.cache = root / 'hub'
for model in load_catalog()['models']:
    if model['id'] in ('moss-tts-nano', 'moss-image-sft'):
        snapshot = backend.cache / ('models--' + model['modelId'].replace('/', '--')) / 'snapshots' / model['revision']
        snapshot.mkdir(parents=True)
        (snapshot / 'weights').write_bytes(b'fixture')
app = create_app(LocalProjects(root), local_inference_backend=backend)


@app.post('/api/local-model-test/windows')
async def windows():
    app.state.local_models.device.update(platform='Windows', arch='AMD64', supported=False)
    local_hardware.host = lambda: local_hardware.Host(system='Windows', arch='AMD64', memory_bytes=64 << 30)
    card = local_hardware.NvidiaGpu(uuid='GPU-A', name='NVIDIA RTX 4090', vram_mb=24576, driver='590.2')
    local_hardware.nvidia_gpus = lambda: (card,)
    return {'platform': 'Windows'}


@app.post('/api/local-model-test/linux')
async def linux() -> dict[str, str]:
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
